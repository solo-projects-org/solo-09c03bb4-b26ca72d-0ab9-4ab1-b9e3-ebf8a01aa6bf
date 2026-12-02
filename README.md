# 老照片依据核查台

地方档案员用来找出“还得补查原件”的老照片的小系统：Flask 网页 + SQLite，
上传“照片依据”CSV，自动按 **年份区间相交** 且 **追溯所得原件互不重叠** 筛选依据对，
下载整册核查 CSV；没有符合条件依据对的照片标为 **待补证**。

- 技术栈：Python 3.11+ / Flask 3 / SQLite（标准库 sqlite3）/ Gunicorn / Docker Compose
- 无前端构建、无外部 CDN，页面样式与脚本全部本地提供
- 所有判定逻辑、导入事务、快照制表都有 `tests/` 下的 31 个自测用例覆盖

---

## 一、快速开始（Docker Compose，推荐）

```bash
docker compose up --build
```

启动后打开 <http://localhost:8000>。

- 容器首次启动会自动执行 `python -m app.cli seed-sample --if-empty`，
  把 `samples/sample_basis.csv`（5 张照片、18 条依据）导入挂载卷 `archive-data:/data/archive.db`，
  打开页面即可看到 11 个入选依据对、3 张待补证照片。
- 想从空库开始：页面右上角/样例区有“清空全部数据并重置”，或：

  ```bash
  docker compose down -v          # 删除数据卷，下次启动重新播种
  # 或进入容器清空：
  docker compose exec web python -m app.cli reset
  ```

- 健康检查：`curl http://localhost:8000/healthz` → `{"ok":true,...}`
- 停止：`docker compose down`

端口、数据库路径、是否自动播种都可在 `docker-compose.yml` 的 `environment` 中调整
（`PORT` 仅对 `python -m app` 本地运行有效；容器内 Gunicorn 固定监听 8000）。

---

## 二、本地直接运行（不使用 Docker）

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

# 初始化数据库并载入样例（数据库默认在 ./data/archive.db，可用 DB_PATH 覆盖）
python -m app.cli init-db
python -m app.cli seed-sample

# 方式 A：Flask 自带服务器（默认 8000，可用 PORT 改）
python -m app

# 方式 B：与容器相同的 Gunicorn 启动命令
gunicorn -w 2 -k gthread --threads 4 -b 0.0.0.0:8000 --timeout 60 'app:create_app()'
```

运行自测：

```bash
./scripts/selftest.sh            # 或 python -m unittest discover -s tests -v
```

---

## 三、CSV 格式

上传文件为 UTF-8（带 BOM 亦可）或 GBK/GB18030 编码的 CSV，≤16MB。
表头支持中文别名与英文别名，**也支持无表头按位置列**。

### 标准五列（推荐）

| 列 | 表头示例 | 说明 |
|---|---|---|
| 1 | `照片号` | 同一本册照片的编号，同号归为一张照片 |
| 2 | `依据号` | 该条依据的编号，同一照片内唯一；与照片号组成主键 |
| 3 | `起始年` | 整数年份 |
| 4 | `结束年` | 整数年份，**含首尾**；起始年不得晚于结束年 |
| 5 | `引用依据号` | 同张照片内引用的其它依据号，可多条 |

```csv
照片号,依据号,起始年,结束年,引用依据号
ZP-001,JD-01,1932,1934,YJ-01
ZP-001,YJ-01,1928,1936,
ZP-001,JD-02,1930,1938,YJ-02
ZP-001,YJ-02,1925,1940,
```

### 四列写法（年份写成区间）

第三列表头用 `起止年份` / `年份区间` 等，单元格写 `1930-1940`、`1930—1940`、
`1930至1940` 或单年 `1930`（起止相同）：

```csv
照片号,依据号,起止年份（含首尾）,引用依据号
P1,B1,1930-1940,O1
P1,O1,1929-1941,
```

### 多条引用与“原件”

- 一个引用字段内可写多条，分隔符支持 `;` `；` `、` `,` `，` `|` `/` 空白
  （CSV 字段本身可用引号包裹逗号）。例如 `O6;O7`。
- **引用字段留空 = 这一行依据本身就是原件**；此时它的 `依据号` 就是原件号。
- 引用目标必须是**同一张照片**内、合并后存在的依据号，否则算缺失引用。

### 随仓库附带的样例（`samples/`）

| 文件 | 用途 | 预期结果（首批单独导入） |
|---|---|---|
| `sample_basis.csv` | 首批 5 张照片 18 条依据，覆盖全部判定分支 | 11 个依据对；`ZP-002/003/004` 标待补证 |
| `sample_second_batch.csv` | 第二批：替换 `ZP-004/D1` 年份并补录 `D2→D9` | 合并后共 20 条依据、13 对；`ZP-004` 转为 2 对，待补证降为 2 张 |
| `bad_missing_ref.csv` | 引用不存在的 `XB-09` | 整批退回（HTTP 400 / 页面错误清单），库内不变 |
| `bad_cycle.csv` | `CY-A ↔ CY-B` 互相引用 | 整批退回，库内不变 |

样例的设计意图：

- `ZP-001`：两条独立引用链（`JD-01→YJ-01`、`JD-02→YJ-02`），年份大面积相交，
  跨链的 4 个依据对全部入选；同链内的对因共享原件被排除。
- `ZP-002`：`B1/B2 → S1 → O3`，所有依据追溯到同一原件 `O3` → 0 对 → 待补证。
- `ZP-003`：两条链年份（1905–1920 与 1975–1990）完全不相交 → 0 对 → 待补证。
- `ZP-004`：仅一条无引用依据 `D1`（即原件）→ 待补证；第二批补入独立链后产生 2 对。
- `ZP-005`：多引用（`E1 → O6;O7`）与端点相接（`O6` 结束于 1965、`E2` 起始于 1965，
  含首尾算相交）等边界情形，共 7 对。

---

## 四、判定规则

1. **建图**：每个 `(照片号, 依据号)` 是一个节点，引用字段是指向同照片其它节点的有向边；
   无出边（引用为空）的节点是原件，其依据号即原件号。
2. **追溯**：从每条依据沿引用边传递，收集所有可达末端节点的依据号，得到
   “追溯所得原件号集合”；同时生成可读追溯路径（页面“逐张追溯明细”与 CSV 的
   `追溯路径A/B` 列）。
3. **配对**：对每张照片枚举所有无序依据对 `(A, B)`，当且仅当
   - 年份区间（含首尾）有交集：`max(起A, 起B) <= min(止A, 止B)`；
   - 双方追溯原件集合**互不重叠**（交集为空）。

   才写入清单，并附 `重合起始年`、`重合结束年`、`重合年份区间`、
   `追溯原件号A/B`（多个用 `;` 连接）。
4. **待补证**：某张照片没有任何入选依据对时，CSV 输出一行
   `核查状态=待补证`（页面有同名徽标），说明现有依据条数与原因。
5. **整批合并与退回**：
   - 新批按 `(照片号, 依据号)` 与库内合并：同键覆盖（替换），新键插入（补录）；
   - 先做整批结构校验（年份、空键、批内重复键），再在**合并后的完整图**上做
     缺失引用与循环检测；
   - 任一问题 → 整批不写入任何 `basis`，原依据原样保留，仅在 `batches` 表留
     `rejected` 审计记录，页面/API 返回带行号与依据号的中文错误清单；
   - 全部通过才在一个事务里 upsert 并记录 `accepted` 批次。
6. **制表快照**：点击“开始制表”时，先把当时全部依据序列化为
   `reports.snapshot_json` 并落一条报表记录，清单 CSV 只从该快照计算、永久保存。
   制表之后（甚至制表“期间”）仍可上传更正，但任何历史清单都采用**开始制表时**
   的依据；每次制表都是一条不可变记录，可在“制表记录”页反复下载。
   首页另有 `/export.csv` 提供按当前最新数据即时生成的清单（不等同快照）。

### 下载的 CSV 列

```
照片号, 核查状态, 依据号A, 依据号B, 重合起始年, 重合结束年, 重合年份区间,
追溯原件号A, 追溯原件号B, 追溯路径A, 追溯路径B, 说明
```

文件以 UTF-8 BOM 输出，Excel 直接打开中文不乱码；文件名形如
`整册核查清单-制表1-20261202-164500.csv`（RFC 5987 编码）。

---

## 五、网页与 HTTP API

网页（<http://localhost:8000>）：

- `/` 核查台：统计卡片、上传（文件或粘贴文本）、样例下载/一键载入/试传坏批、
  入选依据对表、待补证照片表、逐张追溯明细、最近批次记录、规则说明。
- `/reports` 制表记录列表；`/reports/<id>` 清单预览；`/reports/<id>/download` 下载快照 CSV。
- `POST /tabulate`：创建快照制表；表单按钮“制表并直接下载 CSV”带 `download=1` 时直接返回文件。
- `POST /upload`：表单上传（multipart 字段 `file`，或表单字段 `csv_text`），
  成功/失败均重定向回首页并显示闪存消息。
- `POST /seed-sample/<name>`：白名单样例一键载入；`POST /reset`：清空重置。
- `GET /sample-files/<name>`：下载 `samples/` 下白名单文件；`GET /healthz` 健康检查。

JSON / 程序化接口：

```bash
# 上传 CSV（multipart）
curl -F "file=@samples/sample_basis.csv" http://localhost:8000/api/upload

# 也支持 JSON 或原始 CSV 体
curl -X POST http://localhost:8000/api/upload -H 'Content-Type: application/json' \
     -d '{"csv":"照片号,依据号,起始年,结束年,引用依据号\nP1,A,1900,1910,\nP1,B,1905,1915,\n"}'

# 当前状态（统计 + 全部依据对 + 待补证 + 逐照片节点/追溯）
curl http://localhost:8000/api/state

# 即时清单 / 快照制表
curl -OJ http://localhost:8000/export.csv
curl -X POST http://localhost:8000/tabulate -d 'download=1' -o checklist.csv
```

`/api/upload` 成功返回 `{ok:true, summary:{...}, state:{...}}`；
整批退回返回 HTTP 400 与 `{ok:false, errors:[...]}`，且库内数据不变。

---

## 六、目录结构

```
/workspace
├── app/
│   ├── __init__.py        # create_app 工厂
│   ├── __main__.py        # python -m app 本地启动
│   ├── cli.py             # init-db / seed-sample / reset
│   ├── config.py         # 路径与 DB_PATH
│   ├── db.py              # SQLite 连接与表结构
│   ├── csv_format.py      # 宽容解析上传 CSV、渲染清单
│   ├── graph.py           # 引用图、缺失/循环校验、原件追溯
│   ├── analysis.py        # 配对判定、清单记录与 CSV 生成
│   ├── importer.py        # 整批校验 + 原子合并/退回
│   ├── reports.py         # 制表快照
│   ├── web.py             # 路由与 API
│   ├── templates/         # base/index/reports/report_detail
│   └── static/styles.css
├── samples/               # 可试用样例（含两个应退回的坏批）
├── tests/                 # 31 个 unittest（判定/导入/HTTP/快照）
├── scripts/selftest.sh
├── Dockerfile
├── docker-entrypoint.sh
├── docker-compose.yml
├── requirements.txt
└── README.md
```

数据库三张表：`basis`（依据，主键 `(photo_no,basis_no)`）、`batches`（批次审计）、
`reports`（制表快照与 CSV 全文）。

---

## 七、自测与实测记录

- `python -m unittest discover -s tests -v`：**31 个用例全部通过**，覆盖
  样例精确对数（11 对 / 3 待补证；第二批后 13 对 / 2 待补证）、
  含首尾端点相交、多原件集合、共享原件排除、缺失引用/循环（含替换引入的环）整批退回且原数据不变、
  批内重复键、坏年份、GBK 与四列区间表头、无表头五列、BOM 输出、
  Flask test client 全流程，以及**制表后再上传、旧清单字节不变**的快照隔离。
- 另在本机用与容器相同的 Gunicorn 命令（`app:create_app()`，2 worker + gthread）
  起服务，用 curl 实测：健康检查、`/api/state` 统计、`/export.csv` 内容、
  坏批 API 400 与表单 302+中文错误闪存、`/tabulate` 生成 #1、
  上传第二批后 `reports/1/download` 与首次下载 `cmp` 完全一致且不含 `D9`、
  新制表 #2 含 `D9` 与新对、页面与静态资源 200、样例下载与一键载入。

> 说明：构建本交付物的沙箱内没有 Docker daemon / docker CLI（也无 root），
> 因此未能在该沙箱内实际执行 `docker compose up --build`；
> Compose YAML 已通过解析校验，Dockerfile 的启动命令已用同款 Gunicorn 实测。
> 在装有 Docker 的环境执行 `docker compose up --build` 即可按上述方式验收。

## 八、边界与未完成项

- 面向单机档案室内网使用，未加登录鉴权/多用户与操作权限；`SECRET_KEY` 可由环境变量覆盖。
- 制表在请求内从快照同步生成（数据量为档案 CSV 规模，毫秒级）；
  `reports.status` 保留 `running/ready/failed` 状态位与失败信息，但没有独立后台任务/进度条。
- 更正路径按需求设计为“上传新批补录/替换”，未提供逐条编辑/删除依据的 UI
  （`POST /reset` 可整体清空；需要单条删除时可再扩展）。
- 年份按整数公元年处理，不支持公元前/农历/民国纪年换算；如有需要可在 `csv_format` 扩展。
- 未做容器镜像的多架构构建与 CI；`requirements.txt` 固定了 Flask/Gunicorn 主版本。
