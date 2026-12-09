# 纸盒封签压合组合

白岸馆藏装帧车间的纯后端工作流。由压合试片记录驻留秒数、含湿量和纸张克重，校验联合项能否解释剥离力。发布组合强度估计和弱封签复核名单，供包装工艺小试。

## 目录结构

```text
├── backend/                   构建 FastAPI 服务和后台计算进程
│   ├── migrations/            PostgreSQL 建表脚本，定义用户、数据集、计算任务和审核记录
│   ├── scripts/               装载演示账号和样本数据
│   │   └── seed_demo.py       创建演示用户并导入本项目的样本批次
│   ├── src/                   API 和后台任务共用的 Python 源码
│   │   ├── app.py             FastAPI 应用入口，挂载路由和中间件
│   │   ├── worker.py          后台进程入口，领取并执行队列中的计算任务
│   │   ├── domain/            纸盒封签压合组合的输入约束、算法和样本生成逻辑
│   │   │   ├── contract.py    定义观测字段、取值范围和计算参数
│   │   │   ├── algorithm.py   实现多项式交叉项和全批初算预测
│   │   │   ├── retest.py      复测一致性与联合小试放行范围的系统裁决
│   │   │   └── fixture.py     生成演示用的合成观测数据
│   │   ├── models/            读写 PostgreSQL 中的用户、数据集、任务和审计记录
│   │   ├── routes/            提供登录、数据集导入、任务查询和结果审核接口
│   │   ├── schemas/           校验数据集和计算任务的请求字段
│   │   └── services/          处理数据导入、执行计算，并导出审核通过的结果
│   ├── Dockerfile             构建 API 和后台进程共用的镜像
│   └── requirements.txt       后端 Python 依赖
├── gateway/                   Nginx 入口配置，将 HTTP 请求转发至后端 API
└── docker-compose.yml         配置网关、API、后台进程、PostgreSQL 和 Redis
```

## 本机启动

```bash
cp .env.example .env
docker compose up -d --build --wait
curl --fail http://127.0.0.1:18233/healthz
curl --fail http://127.0.0.1:18233/api/workflow
```

直接访问 API 使用端口 19233，通过网关使用 18233，PostgreSQL 映射至 17733。所有对外端口绑定到回环地址。`/openapi.json` 提供请求与响应结构。Redis、PostgreSQL、API、后台作业和 Nginx 网关各自带健康检查。

首次启动会按 `SEED_DEMO=true` 准备 `seal-coupon-p02.csv` 的合成观测及三种角色。可在容器里执行 `docker compose exec -T backend python -m scripts.seed_demo` 重跑装载。密码 `Local-seal-2026!` 仅供本地演示。非演示部署应设置独立的 `JWT_SECRET` 和 `POSTGRES_PASSWORD`，禁用 `SEED_DEMO`，并按部署环境配置 TLS。手工清理使用 `docker compose down`。只有明确要清除本地数据时才加 `-v`。

| 用户 | 角色权限 |
|---|---|
| analyst | 导入观测、提交计算、浏览并下载已发布产物 |
| reviewer | 审核门槛、记录最终结论、读取审计、下载已发布产物 |
| reader | 查看观测、运行摘要和已发布产物 |

## 按班次交接

1. 分析员在 08:30 从 `POST /api/auth/login` 获得令牌。
2. 值班员通过 `GET /api/seal-coupons` 定位 `seal-coupon-p02.csv`。自有批次通过 `POST /api/seal-coupons` 以名称和 JSON 行导入。CSV 文件通过 `POST /api/seal-coupons/csv?name=<文件名>` 上传，请求类型为 `text/csv`。
3. 通过 `POST /api/runs` 提交 `dataset_id` 及可选 `parameters`。重复请求复用 `Idempotency-Key`。
4. 运行从 `queued` 进入 `running`，最终保存 `succeeded` 或 `failed`。使用 `GET /api/runs/{id}` 获取结果。通过 `GET /api/runs/{id}/triage` 分页取得待复核项。
5. 审核员检查 多项式交叉项 指标 `interaction_gain`。门槛为 ≥ 0.05，低质量输出只能拒绝。
6. 审核员向 `PUT /api/runs/{id}/review` 写入 `approve` 或 `reject` 及说明。
7. 下游从 `GET /api/runs/{id}/release` 取带输入 SHA-256 的发布清单，并从同前缀的 `release.csv` 获取观测级或特征级交付。

## 复测后的联合小试放行

初算只决定“能否进小试”，复测回执到齐后由系统裁定本批的实际放行范围，车间与质检均不参与拍板。复测基于一次 `succeeded` 的运行（`run_id`）。

1. 分析员分批向 `POST /api/runs/{id}/retest/receipts` 提交复测回执，每枚试片给 `coupon_id` 和复测剥离力 `peel_n`（0–40 N），重复请求复用 `Idempotency-Key`。回执可乱序、可重试。
2. 同一枚试片以**首次封存**为准：数据库主键 `(run_id, coupon_id)` 配合 `ON CONFLICT DO NOTHING`，后到的同号回执（哪怕数值不同）只在 `duplicate_coupons` 里报出，绝不覆盖已确定的名单，并发重试同样安全。
3. `GET /api/runs/{id}/retest/progress` 与 `/status` 跟踪覆盖度，列出已收和待收试片。180 枚全部到齐的当次提交即自动出单；审核员也可在全覆盖后调 `POST /api/runs/{id}/retest/adjudicate` 手动裁定，覆盖不全返回 409。
4. `GET /api/runs/{id}/retest/verdict`（与 `/release` 同内容）给出整批结论、每枚试片的强/弱结论与处置，`/triage` 分页取复核/暂扣名单，`/release.csv` 导出全部 180 行。

裁定规则（阈值见 `domain/contract.py`，可在 `/api/workflow` 的 `retest_release` 查阅）：

- **弱签阈值 11 N**：初算预测 `< 11 N` 的试片一律进复核清单，即使复测转强也不放行；复测实测 `< 11 N` 但预测不弱的暂扣（hold）。恰好等于 11 N 不算弱。
- **复测容差 0.5 N（含边界）**：`|复测值 − 初测值| ≤ 0.5` 视为该枚一致；整批一致比例 `≥ 0.8` 判定复测一致。
- **整批结论由两个独立信号组合**：

| 初算可进小试（interaction_gain ≥ 0.05） | 复测一致 | 整批结论 |
|---|---|---|
| 是 | 是 | `full_release` 全批放行 |
| 是 | 否 | `partial_release` 仅放行强且一致的试片 |
| 否 | 是 | `partial_release` 复测确认的强签可放行，弱签仍复核 |
| 否 | 否 | `withhold` 整批暂扣，放行范围为空 |

每枚试片都有强/弱结论，并划入 `release`、`review`、`hold` 三类之一，三者互不相交且合计覆盖整批。从复测回执提交到出单在百毫秒量级，远低于 2 秒上限（测试 `test_full_batch_adjudication_under_two_seconds` 守底）。


登录请求样例

```bash
curl --fail http://127.0.0.1:18233/api/auth/login \
  -H 'Content-Type: application/json' \
  -d '{"username":"analyst","password":"Local-seal-2026!"}'
```

后续请求需提供 `Authorization: Bearer <access_token>`。读接口使用 `limit`、`offset` 分页。数据名称在同一工程内唯一，重复上传相同内容返回同一批次 ID。

## 观测与算法

每行均需提供批次内唯一的 `id`。范围、参数默认值和错误由 `/api/workflow` 与 API 共同约束。

| 字段 | 输入范围 |
|---|---|
| `dwell_s` | 0.5–12 |
| `humidity` | 20–85 |
| `stock_gsm` | 50–400 |
| `peel_n` | 0–40 |

调优字段为 `ridge_alpha`。可查阅 `backend/src/domain/algorithm.py` 中的拟合、指标和导出字段。`fixture.py` 固定模拟数据随机种子，作业保存输入哈希及算法参数。演示数据用于验证代码和交接流程，门槛为该模拟团队的验收设置。

## 源码

- `backend/src/domain/` 定义观测、算法、复核门槛、复测裁决和样本。
- `backend/src/routes/`、`schemas/`、`services/`、`models/` 分别处理 HTTP、数据结构、业务和查询；复测链路集中在各层的 `retest` 模块。
- `backend/src/worker.py` 执行后台任务。PostgreSQL 保存队列和领取租约，Redis 加速唤醒并执行请求配额。
- `backend/migrations/` 保存数据库约束。`003_retest.sql` 建立复测轮次、首封测量和裁决表。角色、作业状态、审核及复测枚举同时见 `backend/src/enums.py`。
- `backend/tests/` 使用 pytest 覆盖复测领域规则、服务集成、HTTP 链路与边界；运行前需准备可连通的 PostgreSQL 与 Redis，并通过 `DATABASE_URL`、`REDIS_URL`、`JWT_SECRET` 指向它们。

本地开发可在宿主机运行 Python 3.11。安装 `backend/requirements.txt` 并设置 `DATABASE_URL`、`REDIS_URL`、`JWT_SECRET` 后，在 `backend/` 执行 `uvicorn src.app:app` 及 `python -m src.worker`。也可以直接通过 Compose 验证完整工作流。

License: MIT
