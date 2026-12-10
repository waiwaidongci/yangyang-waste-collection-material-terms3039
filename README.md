# yangyang-waste-collection-material-terms

跨街区的废物投放口语类别进入服务后，由废弃物处置地区方言改写流程输出标注禁投歧义的市政回收容器匹配。 业务对象、数据边界和运维流程见[业务说明](DOMAIN.md)。

在词表服务之上新增了[布点公报](docs/BULLETIN.md)：二十个收集点各收一种容器、每点报一百个叫法（两千词条），按报号冻结各区各容器的实有点数；内勤凭报号回读全套确数，车队按各区点数排班、采购按各容器点数订货；东区纸袋格只披露“不足五处”区间 `[0,4]`，同批每张公报合拢后 `0..4` 仍个个可能，并发领报与同单重试不改换已印出的数，两千词条出报低于 500 毫秒。

## 本地运行

```sh
python3 --version
python3 -m unittest
python3 -m service actions
python3 -m service --db state/demo.sqlite3 demo
python3 -m service --db state/demo.sqlite3 audit
python3 -m service --db state/demo.sqlite3 snapshot state/demo-backup.sqlite3
python3 -m service inspect-snapshot state/demo-backup.sqlite3
python3 -m service --db state/live.sqlite3 serve
```

布点公报的十二步端到端演示（出报、报号回读、两方领报、同批合拢、同单重试、撤名除名、旧报可查）：

```sh
python3 -m service --db state/bulletin-demo.sqlite3 demo --scenario fixtures/bulletin-demo.json
```

两千条基线（20 点 × 100 叫法；东区 9 点、全城纸袋 15 点、东区纸袋 4 点）：

```sh
python3 -m service --db state/bulletin.sqlite3 stage-placement-roll --input fixtures/placement-roll.json
python3 -m service --db state/bulletin.sqlite3 issue-placement-bulletin --json '{"report_id":"PB-2026-0001","batch_id":"BATCH-2026-01"}'
python3 -m service --db state/bulletin.sqlite3 read-placement-bulletin --json '{"report_id":"PB-2026-0001"}'
python3 -m service --db state/bulletin.sqlite3 compose-placement-batch --json '{"batch_id":"BATCH-2026-01"}'
```

公报动作、区间披露与并发幂等的完整说明见 [docs/BULLETIN.md](docs/BULLETIN.md)，HTTP 样例见 [examples/bulletin.http](examples/bulletin.http)。

使用 Python 3.11.2。已有 pytest 的环境也可以运行 `pytest -q`。`demo` 读取 `fixtures/demo.json` 并校验每一步的响应。首次演示使用新的 SQLite 路径，下一次完整演示可换一个路径。每个业务动作都是 CLI 子命令，可用 `--input` 接收 JSON 文件或标准输入。`snapshot` 如遇同名目标会返回结构化冲突，`inspect-snapshot --sha256` 可核对预期摘要。

## 容器运行

```sh
docker compose up -d --build --wait
docker compose exec api python3 -m service demo
docker compose exec api python3 -m service audit
curl -fsS http://127.0.0.1:19803/health
docker compose down
```

Compose 默认绑定本机端口 19803，可用 `API_PORT` 覆盖。`SEARCH_DB` 指定本地 SQLite 路径，容器默认使用 `/data/service.sqlite3`。`docker compose down` 保留命名卷。容器内 CLI 和 HTTP 共享该卷。新库演示前可用 `docker compose exec api python3 -m service --db /data/second-demo.sqlite3 demo` 显式选择另一份数据库。

## 目录结构

```text
service/             业务服务包
  __main__.py       运行 python3 -m service 的入口
  cli.py            argparse 子命令及 JSON 输入
  application.py    事务分发、重试回执和审计记录
  http_api.py       ThreadingHTTPServer 接口与错误响应
  storage.py        建表、SQLite WAL 和事务管理
  maintenance.py   SQLite 快照与摘要校验命令
  snapshot.py      复制已提交状态并原子发布备份文件
  snapshot_report.py  备份完整性、摘要与表行数
  domain/           持久化业务状态、约束和计算
    decisions.py       Capture the operator's observed result and safely replay current evidence.
    journal.py         Prepare evidence packets and append immutable publication events.
    postings.py        Build structured posting keys incrementally from admitted evidence mutations.
    semantics.py       Match collection dialects against explicit municipal discard rules.
    withdrawals.py     Maintain corrective incident overlays separately from immutable releases.
    workflow.py        Wire publication, operator review and online evidence retrieval.
    bulletin.py        布点公报：二十点×百叫法台账、报号冻结快照、[0,4] 区间披露、同批合拢与领报幂等
    placement.py       bulletin 的兼容模块名
    roster.py          bulletin 的另一兼容模块名
tests/               领域规则、持久化、HTTP 与 CLI 的回归测试（含 test_bulletin.py）
fixtures/            演示步骤及可复用业务示例输入
  demo.json            词表咨询端到端演示（16 步）
  bulletin-demo.json   布点公报端到端演示（12 步）
  placement-roll.json   两千词条基线台账（20 收集点 × 100 叫法）
scripts/
  generate_placement_fixture.py  生成 placement-roll.json 并核对数字锚点
docs/                API、运维与业务操作步骤（API.md、BULLETIN.md、SCENARIO.md、OPERATIONS.md）
examples/            可执行的 HTTP 请求样例（actions.http、bulletin.http）
Dockerfile           Python 3.11.2 slim 镜像构建
compose.yaml         本机 API 服务、健康检查和 SQLite 命名卷
requirements.txt     依赖清单
pyproject.toml       Python 版本及项目元数据
Makefile             test、demo 和 run 快捷命令
```

## 操作资料

- [HTTP 接口](docs/API.md)与[HTTP 示例请求](examples/actions.http)
- [布点公报说明](docs/BULLETIN.md)与[公报 HTTP 样例](examples/bulletin.http)
- [端到端演示](docs/SCENARIO.md)
- [备份与恢复](docs/OPERATIONS.md)
