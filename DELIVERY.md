# 交付说明 · 演练页「校线排查」

本次在既有 StudioGuard 隔离演练页上新增**校线（接线核对）**能力，对应需求：
耳机听到的声音与接线表对不上时，按「至多一条未锁定线路的实际开关与表上相反
（表上已关的线也算）」做受控试听排查，列出全部符合记录的接法（含接线表全
对），用 minimax 推荐最坏情况下试听次数最少的下一组话筒/耳机；无法解释或无法
区分时说明原因；接法一变就重启；唯一确定一条错线才允许回填实际开关，并按新接
法重算隔离，隔不开也保留回填开关。

## 一、做成的功能

### 1. 校线面板（页面第 3 块，原隔离方案顺延为第 4 块）

* 选**一个话筒**（下拉来自接线表声源 + 耳机必听/禁听名单）和**一副耳机**，
  点「听到了 / 没听到」即记一条记录；同一 `(话筒, 耳机)` 再次作答是改判，
  每条记录可「改为相反结果」或删除（记错可改）。
* 听到判定为 OR：只要有一条**实际开着**的线路把该话筒送到这副耳机就算听到，
  共享送声线对多个目标各自生效。
* 结果区按状态渲染：
  * `exploring`：列出全部符合记录的可能（卡片含每条假设的中文说明与开关差），
    并给出推荐测试 `话筒 → 耳机`、**最坏情况下剩余试听总次数（含本次）**、
    两个结果分支各自的候选数与后续最坏次数；「选用这组话筒/耳机」一键填下拉。
  * `identified`：唯一结论。若是某条错线，给出「回填实际开关并重算隔离」按钮；
    若是「接线表全对」，明确无错线、不提供回填。
  * `contradiction`：没有接法能解释全部记录，给出四条可能原因（多线同时相反、
    锁定线被动、记录记错、接法刚变），可直接改记录。
  * `indistinguishable`：剩余可能的听感矩阵完全相同（并行冗余线/共享线被覆盖
    等），说明为何试听无法区分、需到机柜核线，且不允许单条回填。
* 「载入校线示例」载入专用 `CAL_SAMPLE`；「清空记录」重置。
* **接法变更自动重启校线**：前端对线路五元组（编号/声源/目标/锁定/开关）与耳机
  编号做指纹；编辑任意线路字段、勾选锁定、试关/恢复、增删线路或耳机、保存名单
  后服务端 adopt、载入示例、清空等都会在指纹变化时清空记录与结论并显示提示；
  带序号的响应守卫避免旧请求回写。
* 回填成功后：接线表对应行立即变为新开关状态（如开→已关，出现「恢复」按钮与
  删除线样式），第 4 块隔离方案用新接法重算；无解时第 4 块显示原因，校线提示
  明确「开关按要求保留，未因无解回退」。

### 2. 后端 `calibration.py`（新增，纯逻辑、无新依赖）

* `build_hypotheses(state)`：`table` + 每个非锁定线路一个 flip 假设（含
  `closed=true` 的已关线；锁定线不生成），最多 13 种。
* `Hypothesis.predicts`：按假设的实际开关做 OR 听感判定。
* `analyze(state, records)`：校验记录、过滤一致假设、判定四种状态；
  `minimax_recommendation` 在候选假设位掩码子集上记忆化递归（≤2¹³），终点为
  单假设或听感签名全同的不可区分类，按测试登记顺序确定性破平。
* `apply_backfill(state, line_id)`：翻转指定线的 `closed`，由接口在诊断唯一时
  调用。

### 3. HTTP 接口（`app.py`，与既有无会话风格一致）

| 接口 | 行为 |
| --- | --- |
| `GET /api/calibrate/sample` | 返回校线示例 `CAL_SAMPLE` |
| `POST /api/calibrate/analyze` | 入参同 `/api/solve` 的 state 外加 `records`；返回 `analysis`（状态、原因、提示、候选、推荐、归一化记录）；记录非法/耳机未登记返回 400 |
| `POST /api/calibrate/backfill` | 服务端重算诊断；仅当唯一结论是所命名线路的 flip 时 200，返回与 `/api/solve` 同构的 `state/solution/plan/verification` 外加 `backfill`；结论不唯一或线路不符返回 409 且原样返回 state 与 analysis；线路不存在返回 400。回填后隔离无解仍 200 且保留开关 |

`Dockerfile` 的 COPY 已加入 `calibration.py`；`docker-compose.yml` 不变
（构建 `.`、端口 8000、只读根文件系统 + tmpfs `/tmp`、no-new-privileges）。

### 4. 校线示例 `CAL_SAMPLE`（9 线 / 4 耳机）

* `CL1`：`Kick → Drummer、Bassist` 共享送声（非锁定）——自测路径 A；
* `CL6`：`Kick → Singer` 唯一线路，Singer 必听 Kick——自测路径 B（回填后无解）；
* 另有锁定锚线 `CL2/CL5` 与隔离名单，使示例表本身可隔离（最少切 `CL1/CL7/CL8`）。

## 二、改动文件

| 文件 | 改动 |
| --- | --- |
| `calibration.py` | 新增（约 410 行）：假设空间、记录校验、状态判定、精确 minimax、回填 |
| `tests/test_calibration.py` | 新增 20 个测试（引擎/API/两条自测路径/独立 minimax 预言机/自适应收敛） |
| `tests/live_selfcheck.py` | 新增零依赖 live 自测脚本（对运行中的栈跑 26 项页面同构检查） |
| `app.py` | 新增 `import calibration`、3 个校线接口、`CAL_SAMPLE`；`_response` 支持 extra |
| `templates/index.html` | 新增第 3 块校线面板；隔离方案改编号 4 并更新提示 |
| `static/app.js` | 新增校线会话/指纹重置/渲染/记录改删/推荐采用/回填/示例加载（约 260 行） |
| `static/styles.css` | 新增校线控件、记录徽章、候选卡、推荐卡、状态横幅与移动端样式 |
| `Dockerfile` | `COPY engine.py calibration.py app.py ./` |
| `README.md` | 新增「校线排查」章节、接口行、测试与自测说明，指向本文件 |
| `DELIVERY.md` | 本交付说明 |

`engine.py`、`docker-compose.yml`、`requirements*.txt`、既有两个测试文件未改。

## 三、实测结果（本沙箱内真实执行）

> 环境限制：本执行沙箱**没有 docker / docker-compose / podman 等运行时**，
> 当前用户 uid=1001 非 root、无 sudo、`unshare -U` 被拒、无 `/var/run/docker.sock`，
> 因此无法在此机实际执行 `docker compose up`。作为等价验证，我用容器
> `Dockerfile` 的**同一条启动命令**（`gunicorn --bind 0.0.0.0:8000 --workers 2
> app:app`，依赖按 `requirements.txt`/`requirements-dev.txt` 安装）在
> `/workspace` 启动服务，并完成下列测试；compose YAML 与 Docker 构建上下文已
> 校验（服务/端口/只读/tmpfs/security_opt 正确，所有 COPY 源存在）。

1. **单元/接口测试**：`PYTHONPATH=<deps> python3 -m pytest -q`
   → **43 passed**（原 23 个全部保持通过 + 新增 20 个）。其中包括：
   - 假设空间含表上已关线、排除锁定线；OR 听感与共享送声；
   - 共享线 `CL1` 两条目标记录唯一锁定；全对可成为唯一结论；
   - 两条线同时翻转才成立的记录 → contradiction；并行同路由线 →
     indistinguishable 且无推荐；
   - minimax 推荐与独立穷举预言机（全话筒×耳机笛卡尔、子集递归）一致
     （`CAL_SAMPLE` 空记录推荐 `Click→Bassist`、最坏 7；主示例最坏 10）；
   - 按推荐自适应排查：真值为 CL1 时 4 次记录收敛到 CL1（≤7 上界）；真值为
     接线表全对时恰用 7 次排除全部错线，上界紧；
   - API：共享路径回填后可行（cut=`[CL7,CL8]`，核对表全 ok）；CL6 回填后
     `feasible=false`、失败证据含 `Singer`/`Kick`，且返回 state 与再次
     `/api/solve` 都保留 `CL6.closed=true`；歧义回填 409、错线名 409、未知线 400。
2. **JS 语法**：`node --check static/app.js` 通过；全部 Python 文件
   `py_compile` 通过；Flask 路由表正常注册 9 条路由（无 endpoint 覆盖）。
3. **Live HTTP 自测**：`python3 tests/live_selfcheck.py` 对运行中的 gunicorn
   → **ALL LIVE CHECKS PASSED（26 项）**，覆盖页面/静态资源可达且含新面板、
   空记录推荐数值、场景 A 共享送声定位+回填重算、场景 B 回填后无解且开关保留、
   矛盾与 409 守卫；gunicorn 日志无 5xx/Traceback。
4. **真实页面 DOM 点击自测**：用 jsdom 加载 `http://127.0.0.1:8000/` 并执行真实
   `static/app.js`（fetch 透传到 live 服务），脚本模拟用户点击 →
   **ALL PAGE CHECKS PASSED（28 项）**：初始 12 行示例渲染；页面按钮载入校线
   示例（9 行）；不可能记录显示矛盾面板与徽章；「改判」后出现 minimax 推荐
   `Click → Bassist / 最坏 7 次` 且「采用推荐」填下拉；添加线路触发自动重启
   提示并清空记录；手动 `Kick→Drummer=没听到` 诊断出 CL1，两次改判往返后回填
   → 第 4 块显示「隔离成功 · 关 2 条线」、CL1 行变已关（出现恢复按钮）、校线
   提示与记录清空；重新载入示例后 `Kick→Singer=没听到` 诊断 CL6 并回填 →
   第 4 块显示「排不出隔离方案」及 `Singer 再没有线路能送必听话筒 Kick`，
   CL6 行保持已关，校线提示说明开关保留；无意外页面脚本错误。

复跑方式（目标环境，Docker 可用时）：

```bash
docker compose up --build          # 打开 http://localhost:8000
python3 tests/live_selfcheck.py   # 另开终端；默认打 127.0.0.1:8000
# 或容器内/本机：pytest -q
```

页面手工两条自测路径：点「载入校线示例」→ 选 `Kick` / `Drummer` 点「没听到」
→ 应直接锁定 CL1 → 回填看隔离成功；再点「载入校线示例」重置 → 选
`Kick` / `Singer` 点「没听到」→ 锁定 CL6 → 回填看到无解但 CL6 开关保留。

## 四、余项与说明

1. **本机未能实跑 Docker Compose**（沙箱无容器运行时与权限，见上）；镜像构建
   逻辑与启动命令已按 Dockerfile 原样用 gunicorn 验证，`calibration.py` 已加入
   COPY。请在有 Docker 的环境执行 `docker compose up --build` 做最终验收，并用
   `tests/live_selfcheck.py` 复测。
2. 校线会话**不做服务端持久化**：记录保存在页面内存（与既有「数据只保存在本页
   内存」一致），每个分析/回填请求携带全量 state；刷新页面会回到内置主示例。
3. 排查模型按需求限定为「至多一条**未锁定**线与表相反」。若实际是多线同时错、
   锁定线开关异常或非开关类故障（跳线/线材/通道），系统会以 contradiction 或
   无法区分状态明确说明，不会硬给结论。
4. 并行同路由/冗余共享导致的听感等价类无法靠单话筒试听定位到具体线，页面会引导
   物理核线；这是试听信息论上的上限，minimax 只保证在可区分假设间最优。
5. jsdom 页面驱动脚本仅用于本次验收（位于沙箱 `/tmp/sg-tools/page_selftest.js`，
   依赖 `npm i jsdom`），未放入仓库；仓库内交付的零依赖 `tests/live_selfcheck.py`
   覆盖同一组接口与页面资源契约，pytest 覆盖完整逻辑。
6. 工作区 git 索引在会话开始时即为「全部文件 staged deletion + 工作区未跟踪」
   的归档状态；按约定未自行提交，改动均在工作区文件中。
