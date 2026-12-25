# TicketBoard — 多租户工单看板的列表接口性能优化

| | |
|---|---|
| **Stack** | Python 3.12 · Django 5.2 · PostgreSQL 16 · psycopg 3 |
| **Type** | 性能优化（performance optimisation）+ 正确性回归 |
| **Difficulty** | 困难（hard） |
| **Starter workspace** | [`initial/`](initial/) |
| **Reference solution** | [`solution/fix.patch`](solution/fix.patch)（对 `initial/` 应用：`patch -p2 < solution/fix.patch`，见 § 运行） |
| **Independent verifier** | [`verifier/verify.py`](verifier/verify.py) — 75 checks（functional + performance） |
| **Result matrix** | [`matrix.md`](matrix.md) · [`matrix-results.json`](matrix-results.json) |
| **Repository** | https://github.com/723827783-stack/ticketboard-django-perf-benchmark |

## 背景

**TicketBoard** 是一个多租户客服工单看板：每个 tenant 有自己的 ticket；ticket 可以指派给
同 tenant 的 assignee，并带有评论（comment）。前端看板通过一个列表接口拉取工单：

```
GET /api/tickets/?tenant=acme&status=open&priority=high&limit=50&cursor=...
```

接口的规范契约（筛选、排序、键集游标分页、count、字段 schema、租户隔离、错误码）
写在 [`initial/docs/API.md`](initial/docs/API.md)，**这是不能改的行为契约**。

`initial/` 还带一个**极简看板页**：`GET /api/board/`（HTML 表格，`fetch('/api/tickets/?…')` 做筛选和 cursor「加载更多」）。页面本身无服务端查询，慢的是它调用的列表接口。


starter workspace (`initial/`) 在功能上是对的（`tests/test_api_contract.py` 24 个可见测试
全部通过），但在生产规模的种子数据上**慢得不可接受**。

## 数据集（确定性、100% 合成）

```bash
python manage.py seed_tickets          # 默认 --tenants 2000 --tickets 60000 --seed 20261225
```

* **2,000** tenants、**60,000** tickets、**148,908** comments、**4,000** assignees
* tenant `acme` 占 20%（12,000 张票）——既有跨租户的总览列表，也有单一超大户的租户列表
* 分发：status（open 30% / in_progress 25% / resolved 30% / closed 15%）、priority（low/medium/high/urgent）、
  assignee 75% 有、评论 0–6 条/票（平均 ~2.5）
* 数据完全由 `seed_tickets` 里的词表程序化生成，无真实生产数据/个人隐私/凭证

## 症状（starter 实测，本机 Apple M4 / 16GB / PostgreSQL 16 / Python 3.12.16）

| 请求 | p95 | 每请求 SQL 条数 |
|---|---|---|
| `GET /api/tickets/?status=open&limit=50` | **≈ 2.53 s** | **18,065** |
| `GET /api/tickets/?tenant=acme&limit=50` | ≈ 1.75 s | 12,088 |
| `GET /api/tickets/?status=open&priority=high&limit=50` | ≈ 0.48 s | 3,717 |
| `GET /api/tickets/?tenant=acme&status=open&limit=50` | ≈ 0.47 s | 3,690 |
| 上面的第一条 + `cursor=`（第二页） | ≈ 2.59 s | 18,066 |

根因定位留给解题者。**给 solver 的题面是 [`PROMPT.md`](PROMPT.md)**（不含根因/解法）；
本文件是题包说明（评审/买家向，含设计细节与参考解信息）。
（`docs/API.md` 的「Performance budget」一节写了验收用的 workload 与阈值。）

*设计说明（勿放入 solver prompt）*：starter 的反模式是逐行 N+1（comment_count 对所有匹配行
各一条 COUNT）、把整个过滤结果拉进内存再排序/切片、列表的筛选+排序组合没有复合索引；
参考解 = 4 个复合索引 + SQL keyset + select_related + annotate(Count)。

## 任务

在不改变 `initial/docs/API.md` 契约的前提下，让 `GET /api/tickets/` 达到性能预算，并保持
所有功能/回归行为不变。

约束：

1. **契约不变**：查询参数、校验规则（哪些 400/404）、排序 `created_at DESC, id DESC`、
   游标语义（不重不漏、按序走完）、`count` = 过滤后总数（与 limit/cursor 无关）、
   item 字段 schema、时间格式 `YYYY-MM-DDTHH:MM:SSZ`、租户隔离、`GET /api/tickets/<id>/`
   与 `GET /api/stats/` 的行为，全部保持不变。
2. 实现方式自由（可改 schema / migration / 查询 / 视图），契约不变即可。
3. 不得删改/绕过 verifier 或可见测试；不得硬编码结果、不得跳过租户过滤或校验、不得返回
   缓存里的过期数据。数据是静态的（只读接口），所以可以按请求做缓存，但返回内容必须和
   无缓存时一致。
4. `python manage.py test tests` 的 24 个可见契约测试必须仍然全过。
5. 不要修改种子数据命令的默认参数或数据集规模（verifier 会检查 2000/4000/60000/148908）。

## 性能预算（验收用，与 `initial/docs/API.md` 一致）

在默认种子数据上（60,000 工单 / 2,000 租户 / seed 20261225），同一台机器、同一进程：

* workload（每个请求先预热 2 次，再测 20 次取 p95）：
  1. `/api/tickets/?status=open&limit=50`
  2. `/api/tickets/?tenant=acme&limit=50`
  3. `/api/tickets/?status=open&priority=high&limit=50`
  4. `/api/tickets/?tenant=acme&status=open&limit=50`
  5. `/api/tickets/?status=open&limit=50&cursor=<第 1 条请求返回的 next_cursor>`
* **p95 ≤ 250 ms**；**每请求 SQL ≤ 6 条**；**连续 3 轮**都达标。

参考解实测：p95 16.5–58.3 ms（三轮最差 58.3 ms）、SQL 2–3 条（见 `matrix.md` 的 perf 表）。
（不要求非得加索引——只要能达到预算且契约不变，任何实现都会 PASS；见 matrix 的
`variant-b-no-index`。）

## 验收标准（客户 5 条）

1. 一道完整的「Django + Postgres·性能优化」题：任务说明、初始 workspace、参考解、verifier 齐全。
2. 环境能独立启动并稳定复现。
3. verifier 由工程师独立设计复核，覆盖功能与回归，含正确性检查，适用时含性能/交互。
4. 不完整实现与规避测试不通过；不同正确实现均通过。
5. 附来源与授权说明。

## 运行 / 复现

```bash
# 依赖：Python 3.12, Django 5.2.20, psycopg 3.3.10, pgserver 0.1.4
python3.12 -m venv .venv && . .venv/bin/activate
pip install -r initial/requirements.txt -r initial/requirements-dev.txt

cd initial
eval "$(python scripts/dev_postgres.py --export)"   # 起一个本地 PostgreSQL 16 并 export PGHOST/...
python manage.py migrate
python manage.py seed_tickets                        # ~1.5 s
python manage.py test tests                          # 24 visible contract tests -> OK
cd ..

# 跑独立 verifier（默认重建 ticketboard_verify 库、迁移、重灌种子、再测）
python verifier/verify.py --repo initial --json-out /tmp/report.json
# 跑参考解
cp -r initial /tmp/cand-ref && (cd /tmp/cand-ref && patch -p2 < "$OLDPWD/solution/fix.patch")
python verifier/verify.py --repo /tmp/cand-ref --json-out /tmp/report-ref.json

# 复跑整张 pass/fail 矩阵（约 10–15 分钟；会写 verification-artifacts/ 与 verification-log.txt）
python scripts/run_matrix.py && python scripts/render_matrix.py
```

`verifier/verify.py` 的 75 个 check 分为：functional 43（契约/功能 + 2 个 board 页面检查）、correctness 12（分页走查、tie-break 边界、detail 与 SQL 对账、response freshness）、regression 4、performance 16（p95、SQL 数、3 轮稳定、limit 无关的 N+1 守卫 + 2 个运行时随机 workload）。
它只通过 HTTP API + 公开表名（`tickets_tenant` / `tickets_assignee` / `tickets_ticket` /
`tickets_comment`）断言，不 import 候选业务模块、不读候选自己的测试。

## 参考解（`solution/fix.patch`）

* 4 个复合索引（`status,-created_at,-id`；`status,priority,-created_at,-id`；
  `tenant,-created_at,-id`；`tenant,status,-created_at,-id`）
* `select_related("tenant", "assignee")` + `annotate(comment_count=Count("comments"))`
  → 去掉逐行 COUNT 与 N+1
* 键集分页下沉到 SQL（`(created_at,id) < (cursor_ts,cursor_id)` 的 `Q(...)` 条件）
* `total = qs.count()`（不改语义）

## 已知局限 / 备注

* p95 绝对数值与硬件相关；验收以同一台机器上「同一进程、同一库」相对稳定的测量为准
  （本仓库的实测记录见 `verification-log.txt`）。
* verifier 在 `--repo` 指向的候选上运行 `migrate` + `seed_tickets`；种子数据命令的默认
  规模是契约的一部分（见验收 5）。
* 未覆盖：并发写、鉴权（本 benchmark 只做读取路径）、多进程 WSGI 部署差异。
* 来源与授权：见 [`justification.md`](justification.md) 与 [`source-manifest.json`](source-manifest.json)。
