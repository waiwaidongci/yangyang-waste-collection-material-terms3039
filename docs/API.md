# HTTP 接口

| 方法 | 路径 | 响应 |
| --- | --- | --- |
| GET | /health | 数据库就绪状态与 WAL 模式 |
| GET | /v1/actions | 可执行的业务动作名 |
| POST | /v1/actions/{action} | 执行 JSON 对象并返回 result 及 replayed |
| GET | /v1/audit?limit=25 | 最近已提交动作，limit 可取 1–100 |
| GET | /v1/placement-bulletins?batch_id=&limit= | 公报列表（别名 `/v1/bulletins`） |
| GET | /v1/placement-bulletins/{report_id} | 按报号回读冻结公报（别名 `/v1/bulletins/{id}`） |
| GET | /v1/placement-batches/{batch_id}/composition | 同批公报区间合拢结果（别名 `/v1/batches/{id}/composition`） |

POST 请求使用 application/json 和固定 Content-Length，最多 256 KiB。错误返回
`{"error":{"code":"…","message":"…"}}`。400 表示请求格式错误，404 表示路由或动作
不存在，409 表示状态冲突，422 表示业务参数非法，503 表示暂时不可用。

只有明确声明可重放的动作才使用 Idempotency-Key。业务读取始终重新读取状态或权限。
审计接口只返回动作、时间和输入摘要。

## 布点公报动作

布点公报（`service/domain/bulletin.py`，详见 [BULLETIN.md](BULLETIN.md)）
通过同一个 `POST /v1/actions/{action}` 入口暴露，CLI 中每个主名/别名都是
`python3 -m service <action>` 子命令：

- `stage-placement-roll`：导入 `{roll_id, source?, points:[{point_id,
  district|region, container, terms:[…]}]}`，或扁平 `entries`；20 点 × 100
  叫法的基线见 `fixtures/placement-roll.json`（41 KiB，在 256 KiB 限制内）。
- `withdraw-placement-term`：撤叫法；`{point_id}` 默认撤最后一个，可按
  `term`/`term_id`/`position`（支持负数）或 `terms:[]` 指定；最后一个叫法
  撤完该点 `delisted=true`，下期出报除名。
- `issue-placement-bulletin`：从当前台账打印冻结公报，可传 `report_id`、
  `batch_id`、`policy`；返回报号、精确矩阵（`cells`/`region_counts`/
  `container_counts`/`point_roster`）与区间化 `bulletin`。
- `read-placement-bulletin`：`{report_id, view?: exact|public|fleet|procurement}`
  按报号回读；旧报不受后续撤名影响。
- `claim-placement-bulletin`：`{order_id, role: fleet|procurement|backoffice|
  public, batch_id?}`；`order_id` 业务幂等，同单重试返回同一报号与数字。
- `list-placement-bulletins`：`{batch_id?, limit?, after_seq?}`。
- `open-placement-batch`：开新批次。
- `compose-placement-batch`：`{batch_id}` 合拢同批每张公报的受保护区间，
  返回 `east_paper_possible`（基线为 `[0,1,2,3,4]`）与 `composition_holds`；
  也接受内联 `bulletins`。

`issue-placement-bulletin` 与 `claim-placement-bulletin` 系列在
`REPLAY_ACTIONS` 中，HTTP `Idempotency-Key` 与 CLI `--request-id` 对它们
生效：同键同输入重放返回 `replayed:true` 且不新增公报；同键不同输入返回
409 `request_conflict`。并发同单由 SQLite `BEGIN IMMEDIATE` 串行化，
只打印一次。

受保护格默认策略为 `east-quay` × `paper-sack` 仅披露桶 `[0,4]`
（“不足五处”）；公开/车队/采购响应都不会在该格携带真实计数。
