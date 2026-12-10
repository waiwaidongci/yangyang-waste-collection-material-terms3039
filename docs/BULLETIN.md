# 布点公报（Placement Bulletin）

在现有废物词表服务（`python3 -m service`）上新增的布点公报入口。它把
“二十个收集点、每点一百个叫法、词表两千处”的台账汇总为**按报号冻结的
各区 × 各容器实有点数公报**，并落实东区纸袋格的区间披露、同批合拢不缩
范围、并发领报幂等与两千词条出报 ≤500ms 的约束。

## 业务约定与数字锚点

基线夹具 [`fixtures/placement-roll.json`](../fixtures/placement-roll.json)
由 [`scripts/generate_placement_fixture.py`](../scripts/generate_placement_fixture.py)
生成，共 20 个收集点、每点 100 条叫法（2000 词条）：

| 街区 | 纸袋 paper-sack | 硬塑料 | 其他垃圾 | 玻璃铃 | 人工投放 | 行合计 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 东区 `east-quay` | **4（受保护，仅可披露 [0,4]）** | 2 | 1 | 1 | 1 | **9** |
| 西区 `west-yard` | 5 | 0 | 0 | 0 | 0 | 5 |
| 老城 `old-town` | 4 | 0 | 0 | 0 | 0 | 4 |
| 南区 `south-market` | 2 | 0 | 0 | 0 | 0 | 2 |
| **列合计** | **15** | 2 | 1 | 1 | 1 | **20** |

题目给定的“东区九处、全城纸袋十五处、东区纸袋不足五处”由此同时成立；
真实的东区纸袋点数为 4，正好落在唯一允许披露的桶 `[0,4]`（“不足五处”）。

## 角色与读法

- **内勤**：出报后拿到 `report_id`（报号），用 `read-placement-bulletin`
  回读该报冻结的**全套确数**（`cells` / `region_counts` / `container_counts`
  / `point_roster`）。报号即能力，服务不另设鉴权（与现有私有部署一致）。
- **车队**：`claim-placement-bulletin` 带 `role="fleet"`，只返回
  `region_counts`（各区点数）与 `district_rows`，用于排班。
- **采购**：`role="procurement"`，只返回 `container_counts`（各容器点数）与
  `container_rows`，用于订货。
- **公开公报**：`role="public"` 或 `read ... view="public"`，交叉表中受保护
  格子只给区间 `range:[0,4]` 与 `possible_values:[0,1,2,3,4]`，不含真实计数。

每条公报在打印时把**精确快照**与**区间化公报**一并序列化进
`bulletin_report` 表；之后台账再怎么改，旧报号读到的仍是原数。

## 生命周期：撤名除名与旧报可查

1. `stage-placement-roll` 导入/幂等重放整份台账（`roll_id` + 内容摘要防复用）。
2. `withdraw-placement-term` 撤掉一个叫法；不带选择器时默认撤该点**最后
   一个**叫法。某点叫法数降到 0 时 `status="retired"`、`delisted=true`。
3. 再次 `issue-placement-bulletin` 出下期公报时，聚合只统计仍有叫法的点，
   被除名点自然消失；上一期报号（如 `PB-OLD`）照旧返回原点数。

## 同批合拢（composition）

一次出报/领报归入一个 `batch_id`（同批；缺省使用当前最新批次，也可显式
传 `batch_id` 或 `new_batch:true` 开新批）。`compose-placement-batch` 读取
同批**每张已发公报**中对受保护格子打印的区间声明，逐格取交集并枚举整数
可能值。默认策略下每张公报对 `east-quay/paper-sack` 都打印 `[0,4]`，因此
无论发了多少张、两方并发领了多少回，合拢结果仍是 `[0,1,2,3,4]`，从零到四
个个可能，`composition_holds=true`。

也可以把若干公报信封直接内联给 `compose-placement-batch`
（`bulletins=[...]`）做纯合拢计算；领域函数 `bulletin.fold_claims` 可单独
使用。

## 并发与同单重试

- 所有写动作在 SQLite `BEGIN IMMEDIATE` 事务内执行，WAL 模式下并发打印串行化。
- 领报/出报载荷可带 `order_id`（领报单）。同一 `order_id` 的并发请求只有
  第一笔真正打印，其余返回冻结响应并置 `order_replayed=true`，报号与数字
  完全不变；台账在打印后发生变化也不影响该单已印出的数。
- `issue-placement-bulletin` 与 `claim-placement-bulletin`（含各别名）同时
  声明在 `workflow.REPLAY_ACTIONS`，因此 HTTP `Idempotency-Key` 与 CLI
  `--request-id` 的回执去重同样生效：同键同载荷只执行一次，同键异载荷返回
  409 `request_conflict`。

## 性能

两千词条的聚合是单条 `GROUP BY` SQL 加确定性的矩阵拼装。基线夹具上
`issue-placement-bulletin` 的领域计时 `generation_ms` 约 0.4 ms，
`Application.dispatch` 端到端（含审计、序列化）约 10 ms；
`tests/test_bulletin.py::CanonicalRollTests.test_report_generation_from_2000_terms_is_under_500ms`
断言端到端 < 500 ms。

## 动作一览（均为 `python3 -m service` 子命令 / `POST /v1/actions/<name>`）

主名与常用别名指向同一处理函数：

| 用途 | 主动作 | 常用别名 |
| --- | --- | --- |
| 导入台账 | `stage-placement-roll` | `import-placement-roll`、`stage-placement`、`stage-collection-sites`、扁平 `entries` 也可 |
| 撤叫法 | `withdraw-placement-term` | `remove-placement-term`、`withdraw-placement-name`（支持 `point_id` + `term`/`term_id`/`position`/`terms`，缺省撤最后一个） |
| 出公报 | `issue-placement-bulletin` | `publish-placement-bulletin`、`publish-bulletin`、`issue-bulletin`、`create-bulletin`、`print-placement-bulletin`、`publish-placement-report` |
| 报号回读 | `read-placement-bulletin` | `get-placement-bulletin`、`read-bulletin`、`get-bulletin`、`read-placement-report`（`view=exact|public|fleet|procurement`） |
| 角色领报 | `claim-placement-bulletin` | `claim-bulletin`、`receive-placement-bulletin`、`claim-placement-report`（`role=fleet|procurement|backoffice|public`，`order_id` 幂等） |
| 公报列表 | `list-placement-bulletins` | `bulletin-history`、`list-bulletins`、`list-placement-reports` |
| 开新批 | `open-placement-batch` | `new-placement-batch` |
| 同批合拢 | `compose-placement-batch` | `compose-bulletin-batch`、`bulletin-composition`、`batch-composition` |
| 当前台账汇总 | `placement-roll-summary` | `placement-counts` |

输入的街区/容器既接受服务既有码（`east-quay`、`paper-sack` 等），也接受
中文业务名（`东区`、`纸袋`、`塑料桶`）与常见别名，统一归一到同一键；
披露策略可通过请求里的 `policy.protected` 覆盖默认规则。

除通用动作端点外，HTTP 还提供只读 REST 路由：

- `GET /v1/placement-bulletins?batch_id=&limit=`（别名 `/v1/bulletins`）
- `GET /v1/placement-bulletins/{report_id}`（别名 `/v1/bulletins/{report_id}`）
- `GET /v1/placement-batches/{batch_id}/composition`（别名 `/v1/batches/...`）

## 可复现演示

```sh
# 1) 十二步端到端场景（小台账：出报、回读、两方领报、合拢、同单重试、
#    撤名除名、下期出报、旧报照原数可查），逐步校验响应字段
python3 -m service --db state/bulletin-demo.sqlite3 demo \
  --scenario fixtures/bulletin-demo.json

# 2) 两千条基线：导入 -> 出报 -> 内勤回读
python3 -m service --db state/bulletin.sqlite3 \
  stage-placement-roll --input fixtures/placement-roll.json
python3 -m service --db state/bulletin.sqlite3 \
  issue-placement-bulletin --json '{"report_id":"PB-2026-0001","batch_id":"BATCH-2026-01"}'
python3 -m service --db state/bulletin.sqlite3 \
  read-placement-bulletin --json '{"report_id":"PB-2026-0001"}'
python3 -m service --db state/bulletin.sqlite3 \
  compose-placement-batch --json '{"batch_id":"BATCH-2026-01"}'

# 3) 重新生成基线夹具
python3 scripts/generate_placement_fixture.py

# 4) 测试
python3 -m unittest tests.test_bulletin -v
python3 -m unittest
```

HTTP 样例见 [`examples/bulletin.http`](../examples/bulletin.http)，接口总览见
[`docs/API.md`](API.md)。
