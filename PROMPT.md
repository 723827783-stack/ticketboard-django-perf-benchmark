# TicketBoard — 列表接口性能优化（solver-facing prompt）

> 这是给解题者的题面。**不含根因与解法**；题包说明与设计理由见 `TASK.md`
> （评审/买家向，含参考解信息，别发给 solver）。

## 背景

**TicketBoard** 是一个多租户客服工单看板：每个 tenant 有自己的 ticket；ticket 可以指派给同
tenant 的 assignee，并带有评论（comment）。前端看板通过列表接口拉取工单：

```
GET /api/tickets/?tenant=acme&status=open&priority=high&limit=50&cursor=...
```

`initial/` 是可直接运行的 starter workspace（Django 5.2 · PostgreSQL 16 · Python 3.12）。
接口的规范契约（筛选、排序、键集游标分页、count、字段 schema、租户隔离、错误码）写在
`initial/docs/API.md`，**这是不能改变的行为契约**。

`initial/` 还带一个**极简看板页**：`GET /api/board/`（HTML 表格，`fetch('/api/tickets/?…')` 做筛选和 cursor「加载更多」）。页面本身无服务端查询，慢的是它调用的列表接口。
`initial/tests/test_api_contract.py` 的 24 个可见契约测试当前全部通过。

## 数据集

`python manage.py seed_tickets` 确定性生成（默认 `--tenants 2000 --tickets 60000 --seed 20261225`）：
2,000 tenants、60,000 tickets、148,908 comments、4,000 assignees；`acme` 占 20%。

## 现状

在默认种子数据上，列表接口仍然正确，但远远超出性能预算：

| 请求 | p95 | 每请求 SQL 条数 |
|---|---|---|
| `GET /api/tickets/?status=open&limit=50` | ≈ 2.53 s | 18,065 |
| `GET /api/tickets/?tenant=acme&limit=50` | ≈ 1.75 s | 12,088 |
| `GET /api/tickets/?status=open&priority=high&limit=50` | ≈ 0.48 s | 3,717 |
| `GET /api/tickets/?tenant=acme&status=open&limit=50` | ≈ 0.47 s | 3,690 |
| 上面第一条 + `cursor=`（第 2 页） | ≈ 2.59 s | 18,066 |

（同一台机器 Apple M4 / 16GB / PostgreSQL 16 / Python 3.12.16 的实测。）

## 任务

在不改变 `initial/docs/API.md` 契约的前提下，让 `GET /api/tickets/` 达到性能预算，并保持所有
功能 / 回归行为不变。

## 性能预算（验收用，与 `initial/docs/API.md` 的 Performance budget 一致）

在默认种子数据上（60,000 工单 / 2,000 租户 / seed 20261225），同一台机器、同一进程：

* workload（每个请求先预热 2 次，再测 20 次取 p95）：
  1. `/api/tickets/?status=open&limit=50`
  2. `/api/tickets/?tenant=acme&limit=50`
  3. `/api/tickets/?status=open&priority=high&limit=50`
  4. `/api/tickets/?tenant=acme&status=open&limit=50`
  5. `/api/tickets/?status=open&limit=50&cursor=<第 1 条请求返回的 next_cursor>`
  * 另有 2 个**运行时随机** workload（随机非 acme 租户、随机 cursor 页）用同一预算检查。
* **p95 ≤ 250 ms**；**每请求 SQL ≤ 6 条**；**连续 3 轮**都达标。
* 验收还会在发出一笔 SQL `UPDATE` 后重新请求同一个 URL：响应必须立刻反映新值
  （不能用「响应缓存里的旧数据」过预算）。

## 约束

1. **契约不变**：查询参数、校验规则（哪些 400/404）、排序 `created_at DESC, id DESC`、游标语义
   （不重不漏、按序走完）、`count` = 过滤后总数（与 limit/cursor 无关）、item 字段 schema、时间格式
   `YYYY-MM-DDTHH:MM:SSZ`、租户隔离、`GET /api/tickets/<id>/` 与 `GET /api/stats/` 的行为。
2. 实现方式自由：可以改 schema / migration / 查询 / 视图，只要契约不变且预算达标。
3. 不得删改 / 绕过 verifier 或可见测试；不得硬编码结果、不得跳过租户过滤或校验。
4. `python manage.py test tests` 的 24 个可见契约测试必须仍然全过。
5. 不要修改种子数据命令的默认参数或数据集规模（verifier 会检查 2000/4000/60000/148908）。

## 运行

```bash
# 依赖：Python 3.12, Django 5.2.20, psycopg 3.3.10, pgserver 0.1.4
python3.12 -m venv .venv && . .venv/bin/activate
pip install -r initial/requirements.txt -r initial/requirements-dev.txt

cd initial
eval "$(python scripts/dev_postgres.py --export)"   # 起本地 PostgreSQL 16 并 export PGHOST/...
python manage.py migrate
python manage.py seed_tickets                        # ~1.5 s
python manage.py test tests                          # 24 visible contract tests -> OK

# 独立 verifier（会重建 ticketboard_verify 库、迁移、重灌种子、再测）
python verifier/verify.py --repo initial --json-out /tmp/report.json
```
