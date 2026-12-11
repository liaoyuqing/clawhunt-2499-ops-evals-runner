# 运营辅助功能模板评测运行器（ops.evals，题号 S5-OPS-040）

一个离线批跑的 CLI 工具：把同一批评测样例分别喂给基线模板（默认 `v1`）和目标模板（默认 `v2`），
用同一套检查器算出指标、对比版本差异、套用闸门规则，并落盘一份可复核的报告（Markdown + 单文件 HTML）。
工具只写 `evals/runs/` 下的离线文件，不写任何业务库表。

## 1. 一句话用法

```bash
# 主入口（v2 对 v1 对比；默认 stub，真实网关加 --gateway http）
python -m ops.evals run --function event_plan --template-version v2 --baseline v1

# 主入口的真实网关形态：v1 是基线、v2 是目标，差异由网关输出决定
python -m ops.evals run --function event_plan --template-version v2 --baseline v1 \
  --gateway http --gateway-url https://gateway.example.com
```

`--gateway stub`（默认）只是离线自检的固定口径（AC1 要求 v1 对 v1 差值恒 0，必须任何机器可复算）；
证明「v2 与 v1 的差异不是桩编的」走同一入口的 `--gateway http`，见 §1.5 的真实 HTTP 证据链。

退出码：`0` 通过 / `1` 闸门判 FAIL / `2` 运行错误（配置、数据、网关不可恢复错误）。

### 1.1 AC1 / AC2 可直接复制的自检命令

AC1（**固定评分 CSV + 确定性 stub** 的可复现自检：v1 vs v1，各维度差值必须为 0，退出码 0）：

```bash
python -m ops.evals run --function event_plan --template-version v1 --baseline v1 --gateway stub --seed 42 \
  --ratings-a evals/scorers/rater_a.csv --ratings-b evals/scorers/rater_b.csv \
  --out evals/runs --run-id selfcheck-demo
```

末两级输出为 `[ops.evals] html: evals/runs/selfcheck-demo/report.html` 与 `[ops.evals] GATE: PASS exit=0`；
`run.json` 里三条维度 check 的 `drop` 均为 0。

AC2（单点降分演示：relevance 整体下调 0.5，闸门必须 FAIL、退出码 1）：

```bash
python scripts/demo_downgrade_half.py
```

末行 `RESULT: PASS downgrade=0.5 dimension=relevance gate=FAIL exit_code=1`（脚本自身退出码 0，含义是「演示成功」）。
单测版：`python -m pytest -o addopts= -q tests/test_downgrade_half_point.py`，末行 `5 passed`。

#### 均分是怎么来的（可复算，不是手填）

`evals/runs/selfcheck-demo/report.md` 第 3 节的 3.55 / 3.48 / 3.50 来自已提交的两份评分 CSV，
分母不是 20，而是 **20 个样例 × 2 名评分人 = 40 条评分**，分子是全部原始分之和：

- relevance：rater_a 合计 68.0 + rater_b 合计 74.0 = **142.0** → 142 / 40 = **3.55**
- completeness：68.0 + 71.0 = **139.0** → 139 / 40 = 3.475 → 展示 **3.48**
- actionability：68.5 + 71.5 = **140.0** → 140 / 40 = **3.50**

每个 (样例, 维度) 先取两人平均，再对样例取平均，等价于 `sum(全部原始分) / 评分条数`；
最小刻度是 0.5 / 40 = **0.0125**，所以 3.475 展示成 3.48 并不矛盾（不是 0.05 的整数倍）。
这条口径写在 `ops/evals/ratings.py` 的 `merge_ratings` 文档字符串里，并由脚本复用同一条读取路径复算：

```bash
python scripts/check_score_math.py
# RESULT: PASS dimensions=3 samples=20 raters=2 scores=40 means=3.55,3.48,3.50 report=match
python -m pytest -o addopts= -q tests/test_score_math.py   # 3 passed
```

脚本从 `evals/scorers/rater_a.csv` / `rater_b.csv` 复算三个维度的合计与均分，与报告第 3 节逐一比对；
`tests/test_score_math.py` 另有一条敏感性用例：把 rater_b 的 relevance 全部下调 0.5，合并均分必须精确下降 0.25。

### 1.2 自检为什么不是「恒过的同义反复」：变异用例

桩模式下输出是 `(seed, function, 模板版本, 样例 id)` 的确定性函数，所以 **v1 vs v1 的差值为 0 是可判定的基线**，
不是把答案写死：它证明「同一输入 → 同一输出 → 指标逐位相等」这条链路是通的。真正证明检查器会红的是变异用例——
把运行器的某个环节改坏后，同一条自检命令必须失败：

```bash
python -m pytest -o addopts= -q tests/test_selfcheck_detects_regression.py
```

末行 `9 passed`。覆盖的变异：闸门恒 FAIL、指标聚合把 relevance 压低 0.5、评分合并后注入否决、
Schema 检查器恒失败、桩输出被改坏（缺必填字段）、自检卡片出现非零差值（按运行错误退出 2）；
另有两条有界性质：**改 seed 桩输出必须变化**、**v2 vs v1 必须出现非零差异分**——说明「同版本零差值」
只在同版本同种子时成立，不是所有运行都恒 0。

### 1.3 六个样例运行目录从哪来：一张表 + 一条命令

`evals/runs/` 里提交了 **6 个**样例运行目录（也就是 `check_report_offline.py` 报告的 `files=6`）。
它们不是手工拼的演示文件：每一份都能用下表那条命令、以**同一个 run_id** 原位重跑出来。
带时间戳的 4 个目录名是历史命名（`--run-id` 缺省时的自动命名规则就是「功能-目标版本-vs-基线版本-UTC 时间-s种子」），
为了保持外部引用与截图链接稳定，**保留不改名**；复现时显式传 `--run-id` 全名即可原位覆盖。

| # | 运行目录（= run_id） | 类型 | 复现命令（仓库根执行） |
| --- | --- | --- | --- |
| 1 | `selfcheck-demo` | 自检 v1 vs v1 | `python -m ops.evals run --function event_plan --template-version v1 --baseline v1 --gateway stub --seed 42 --ratings-a evals/scorers/rater_a.csv --ratings-b evals/scorers/rater_b.csv --out evals/runs --run-id selfcheck-demo` |
| 2 | `ac3-demo` | 对比 v2 vs v1 | `python -m ops.evals run --function event_plan --template-version v2 --baseline v1 --gateway stub --seed 42 --ratings-a evals/scorers/rater_a.csv --ratings-b evals/scorers/rater_b.csv --out evals/runs --run-id ac3-demo` |
| 3 | `event_plan-v1-vs-v1-20261210T161312Z-s42` | 自检 v1 vs v1 | `python -m ops.evals run --function event_plan --template-version v1 --baseline v1 --gateway stub --seed 42 --ratings-a evals/scorers/rater_a.csv --ratings-b evals/scorers/rater_b.csv --out evals/runs --run-id event_plan-v1-vs-v1-20261210T161312Z-s42` |
| 4 | `event_plan-v2-vs-v1-20261210T161312Z-s42` | 对比 v2 vs v1 | `python -m ops.evals run --function event_plan --template-version v2 --baseline v1 --gateway stub --seed 42 --ratings-a evals/scorers/rater_a.csv --ratings-b evals/scorers/rater_b.csv --out evals/runs --run-id event_plan-v2-vs-v1-20261210T161312Z-s42` |
| 5 | `channel_copy-v2-vs-v1-20261210T161312Z-s42` | 对比 v2 vs v1 | `python -m ops.evals run --function channel_copy --template-version v2 --baseline v1 --gateway stub --seed 42 --ratings-a evals/scorers/rater_a.csv --ratings-b evals/scorers/rater_b.csv --out evals/runs --run-id channel_copy-v2-vs-v1-20261210T161312Z-s42` |
| 6 | `meeting_summary-v2-vs-v1-20261210T161312Z-s42` | 对比 v2 vs v1 | `python -m ops.evals run --function meeting_summary --template-version v2 --baseline v1 --gateway stub --seed 42 --ratings-a evals/scorers/rater_a.csv --ratings-b evals/scorers/rater_b.csv --out evals/runs --run-id meeting_summary-v2-vs-v1-20261210T161312Z-s42` |

不想逐条敲？四步批量复现 + 自检 + 均分复算（每步的预期末行写在注释里）：

```bash
python -m pip install -r requirements.txt   # Requirement already satisfied: pytest==8.4.2（或 Successfully installed pytest-8.4.2）
python scripts/reproduce_samples.py         # RESULT: PASS runs=6 identical=6 html=6 results=6 requests=6
python scripts/check_sample_runs.py         # RESULT: PASS run_dirs=6 html=6 diff_cards=5 exit_codes_ok=6
python scripts/check_report_offline.py      # RESULT: PASS run_dirs=6 files=6 external_refs=0 scripts=0 styles_inline=6
python scripts/check_score_math.py          # RESULT: PASS dimensions=3 samples=20 raters=2 scores=40 means=3.55,3.48,3.50 report=match
```

`.gitignore` 口径（`evals/runs/` 的入库边界）：仓库根 `.gitignore` 显式列出本地临时评测产物
（`evals/runs/*-local*/`、`evals/runs/local-*/`、`evals/runs/tmp-*/`、`evals/runs/*-scratch*/`、`evals/runs/.tmp/`、
`evals/runs/*.tmp`），所以临时/本地跑不会因为一次 `git add -A` 被带进版本库；上表 6 个目录是**显式批准入库**
的验收样例，不匹配上述任何模式。判据可以直接跑：

```bash
git check-ignore -q evals/runs/selfcheck-demo/report.md; echo $?   # 1 = 不被忽略（入库）
git check-ignore -q evals/runs/local-demo/report.md; echo $?        # 0 = 被忽略（本地临时）
git ls-files evals/runs | cut -d/ -f3 | sort -u                     # 必须正好是上表 6 个 run_id
```

`reproduce_samples.py` 不是「跑一遍看没报错」：它按每份 `run.json` 记录的 function / 模板版本 / 评分人重跑到临时目录，
再逐份比对 `results.jsonl` 与含 `seq` 的 `gateway_requests.jsonl`（逐字节）、`report.md` / `report.html`（抹掉时间戳等环境量后逐字节）、
`run.json`（抹掉时间/耗时/代码版本后逐字段）。任何一份不一致都会打印首个差异行并以 `RESULT: FAIL` 退出 1。
6 份全一致说明：**离线脚本报的 `files=6` 就是这 6 个目录，且都能从当前代码逐字节重放**。

`.gitignore` 口径（`evals/runs/` 的入库边界）：仓库根 `.gitignore` 显式列出本地临时评测产物
（`evals/runs/*-local*/`、`evals/runs/local-*/`、`evals/runs/tmp-*/`、`evals/runs/*-scratch*/`、`evals/runs/.tmp/`、
`evals/runs/*.tmp`），所以临时/本地跑不会因为一次 `git add -A` 被带进版本库；§1.3 表里 6 个目录是**显式批准入库**
的验收样例，不匹配上述任何模式。判据可以直接跑：

```bash
git check-ignore -q evals/runs/selfcheck-demo/report.md; echo $?   # 1 = 不被忽略（入库）
git check-ignore -q evals/runs/local-demo/report.md; echo $?        # 0 = 被忽略（本地临时）
git ls-files evals/runs | cut -d/ -f3 | sort -u                     # 必须正好是 §1.3 表里的 6 个 run_id
```

### 1.4 为什么 AC1 用桩网关，以及怎么证明它不掩盖差异

AC1 的定义是「v1 对 v1、同一份固定评分 CSV、同一确定性 stub，差值恒 0」——要在任何机器、任何时间都能复算出 0，
输入就必须是确定性的，所以自检用桩网关是**定义要求**，不是偷懒；它不证明真实网关端到端可复现。风险在另一头：一个只会
输出 0 的管线也能「通过」自检。为此单独补了一条独立证据链 `scripts/verify_variance_robustness.py`：
它把桩换成**抖动网关**（噪声只由 `(seed, function, template_version, sample_id)` 决定，
因此同一单元格在基线与目标两次调用里逐字节相同，换 seed 才变化），然后跑 12 个 seed 的两组矩阵：

```bash
python scripts/verify_variance_robustness.py --log evidence/r15-variance-robustness.log
# RESULT: PASS seeds=12 same_template_pass=12 degraded_fail=12 identical=1 adversarial_ok=1
python -m pytest -o addopts= -q tests/test_variance_robustness.py   # 5 passed
```

- 同模板矩阵（v1 vs v1）：12/12 次 `gate=PASS`、退出码 0、三个维度 drop 全为 `0.0`——抖动没有把基线噪音成差异；
- 抖动确定性：同 seed 两次运行的 `results.jsonl` 逐字节相同（sha256 一致），换 seed 后 20/20 个样例输出都变；
- 退化目标矩阵（v2 的 relevance 统一改成「同一样例 v1 分数 - 0.5」，并让 v2 少给一个字段）：12/12 次
  `gate=FAIL`、退出码 1、`relevance_drop=0.500`，理由同时含 `relevance` 与 `0.500`——0.5 的落差在抖动下仍然 12/12 被抓；
- 对抗文本渲染：样例 id / 输出 JSON / 评分人名塞入超长中文、emoji、U+2028、`<script>`、`null`，
  `report.md` 与 `report.html` 均正常渲染，HTML 全文 `<script` 为 0，Markdown 围栏外裸 `<script` 为 0 且围栏成对。

抖动网关只在脚本里（`RunOptions.gateway` 注入点），CLI 仍然只有 `stub` / `http` 两种模式；
`jitter` 仅出现在 `run.json` 的 `gateway_mode` 白名单里，供该脚本的产物通过元数据校验。

### 1.5 主 CLI 的非桩对比：`--gateway http` 打真实 HTTP 网关

默认命令（不传 `--gateway`，即 `stub`）本身就是**版本感知**的：`_stub_output` 以 `call.template_version` 分支，v2 在 v1 输出上注入可复现改善（`event_plan` 补 `risks` / `budget_split`，`meeting_summary` 修引用并补 `open_questions`，`channel_copy` 补 `variants` 与完整句），不对两版返回同一份输出。因此默认命令原样跑就能得到 5 张差异卡、三个维度非零 delta 与 `gate=PASS`；`--gateway http` 只是再验传输层，不是差异来源，也不作为 AC1 的可复现证明。`tests/test_default_cli_compare.py` 两条钉住：v2-vs-v1 20/20 输出不同、`data-diff-card="5"`、三维 delta>0、gate PASS；v1-vs-v1 仍 20/20 同一份输出、差值 0.00、PASS。

预检要求「v2 vs v1 的真实差异由主 CLI 入口产生，而不是桩网关自说自话」。入口本身就是 §1 那条
`python -m ops.evals run --function event_plan --template-version v2 --baseline v1`，只把 `--gateway` 从 `stub`
换成 `http`；`scripts/verify_cli_http_compare.py` 用一条命令把这条链跑通并逐项断言：

```bash
python scripts/verify_cli_http_compare.py --log evidence/r16-cli-http-compare.log
# RESULT: PASS cli_runs=3 http_requests=100 v1_vs_v1=zero-delta v2_vs_v1=delta>0 fail_demo=exit1
```

它做的事情（全部标准库，只监听回环，不连任何外部模型）：

1. 起一个 `ThreadingHTTPServer` 假模型网关，只绑定 `127.0.0.1` 随机端口；
2. 假模型**只读请求里的 Prompt** 判断版本：v2 的 system 文本含「可直接执行 / 不少于 120 字 / 引用只能来自」，
   不含这些句子就是 v1。它完全不看 `metadata.template_version`，所以「两版输出不同」只能来自模板文本；
3. 用 `subprocess` 跑**真正的 CLI**（`python -m ops.evals run`，不是 import runner），连跑三次：
   v1-vs-v1 自检、v2-vs-v1 对比、把 relevance 改成「同样例 v1 分 - 0.5」的降分演示；
4. 断言 100 次 HTTP 请求的 `feature_code` / `X-Feature-Code` / `metadata.billing_feature` 全是 `ops.eval`；
   20/20 样例的两版输出逐字节不同；自检三维差值全 0.00 且 `exit 0`；对比三维差值均 > 0 且 `exit 0`；
   降分演示 `exit 1` 且理由含 `relevance 0.500`。

本轮实测（`evidence/r16-cli-http-compare.log`）：v1-vs-v1 三维 `delta=0.00`、`GATE: PASS exit=0`；
v2-vs-v1 `actionability +0.61`、`completeness +0.62`、`relevance +0.58`、`GATE: PASS exit=0`；
降分演示 `relevance -0.50`、`GATE: FAIL exit=1`。对应单测 `tests/test_cli_http_compare.py`（4 条）：
脚本本体末行、假模型只按 Prompt 判版本、http v1 自检零差值、http v2-vs-v1 三维差值与 20/20 输出差异。

口径边界：AC1 的「v1 vs v1 差值恒 0」仍用 `--gateway stub` 固定（离线、任何机器可复算，见 §1.1）；
http 模式只用于证明「差异不是桩编的」，同一条 http 链上的 v1-vs-v1 也仍然必须是 0.00（脚本已断言，
`tests/test_real_gateway_pipeline.py` 另有注入式假 Transport 的同类断言）。

## 2. 目录结构

```
ops/evals/
  __main__.py     python -m 入口
  cli.py          参数解析、环境变量读取、退出码
  runner.py       一次运行的编排：取数、跑两版、合并评分、算指标、过闸门、写报告
  gateway.py      真实 HTTP 客户端 + 确定性桩（同一接口）
  templates.py    模板注册表读取与 Prompt 组装
  dataset.py      评测集读取与校验
  safeload.py     外部输入唯一载入层：字节/深度/键数/重复键/危险键 + 字段级 schema（拒绝即退出码 2）
  errors.py       错误类型：EvalError → InputError / DatasetError / ConfigError / GatewayError
  checks.py       Schema / 期望要点 / 结构完整性 / 引用校验
  ratings.py      两名评分人的 CSV 读取与合并（分差 >1 记分歧）
  metrics.py      逐例结果汇总成指标
  gate.py         闸门规则与边界口径
  report.py       Markdown 与单文件 HTML 渲染
  paths.py        仓库内相对路径展示（报告里不出现本机绝对路径）
  test_support.py 单测 / 演示夹具：假 Transport、派生降分评分 CSV（运行期不 import）

docs/
  determinism.md  确定性口径：桩输出从哪来、差值为 0 的前提、真实网关边界、三步复现
  gateway.md      网关口径：TLS 三层（默认系统 CA / 固定可信包 / 指纹钉扎）、代理开关、凭据只进请求头
evals/
  datasets/       三个功能各 20 例评测集
  templates/      模板注册表（v1 / v2）
  ratings/        每个功能两名评分人的评分 CSV
  scorers/        固定两份评分 CSV（三功能合并版，多一列 function）+ SHA256SUMS 校验清单
  runs/           6 个运行产物样例目录（report.md / report.html / results.jsonl / run.json / gateway_requests.jsonl）：
                  selfcheck-demo、ac3-demo、event_plan-v1-vs-v1-…、event_plan-v2-vs-v1-…、
                  channel_copy-v2-vs-v1-…、meeting_summary-v2-vs-v1-…；每个目录怎么来见 §1.3 的表
scripts/
  verify_determinism.py  确定性自证：同一输入两次逐字节一致 + 自检全 0 + 降分必 FAIL + PII 扫描
                         + 单文件 HTML 离线自证 + 验收截图核对（七项，末行固定 RESULT）
  demo_downgrade_half.py  AC2 单点演示：把 relevance 评分整体下调 0.5 后跑完整流程，闸门 FAIL、退出码 1
                         （末行固定 RESULT，可 grep）
  check_no_pii.py        PII 扫描：邮箱 / 手机号 / 身份证 / @句柄 / 常见姓名黑名单，并扫 HTML 产物里的
                         <script 与 onerror=；命中输出 文件:行 并退出 1
  check_report_offline.py  单文件 HTML 离线自证：无 <script / <link / src= / http(s):// / //cdn，样式全内联
  check_screenshots.py   验收截图核对：evidence/shots 的 PNG 宽度 / 字节数 / sha256 与清单一致
  render_screenshots.py  重渲染验收 PNG（可选依赖 playwright；验收看已提交的图，不跑这个）
  verify_http_gateway.py 真实网关主链自证：HttpGateway + 假 Transport 跑完整 runner，末行固定 RESULT
  check_tls_policy.py    TLS 口径自证：默认校验、固定可信包（ca_bundle）、指纹钉扎真实生效、代理可关、无跳过校验开关
  check_escape_choke_point.py  HTML 转义唯一入口静态自证：AST 扫描 report.py，末行固定 RESULT
  verify_input_guard.py  输入加固反例演示（六类恶意输入）+ ops/scripts 裸解析静态扫描，末行固定 RESULT
  reproduce_samples.py   6 个样例目录逐份重跑到临时目录并比对：results / gateway_requests 逐字节，报告与 run.json 归一化后逐字节
  check_sample_runs.py   样例目录完整性：5 文件齐、feature_code=ops.eval、exit_code 与 gate.status 自洽、每份 5 张卡片
  check_score_math.py    合并均分复算：复用 load_rating_csv / merge_ratings，断言 40 条评分与报告 3.55/3.48/3.50 一致
  check_markdown_safety.py  report.md 注入静态扫描：围栏外的裸 HTML / 图片 / 外链 / javascript: 必须为 0，围栏成对闭合
  check_runtime_deps.py  运行期依赖自证：AST 扫 ops/evals 的 import 全在 stdlib，requirements 只允许 pytest
  check_report_csp.py    报告 CSP 自证：逐份扫 evals/runs/*/report.html 的 Content-Security-Policy meta
  verify_cli_http_compare.py  主 CLI 非桩自证：真 CLI + 回环 HTTP 假模型网关，v1-vs-v1=0、v2-vs-v1>0、降分 FAIL
  verify_diff_ranking.py  差异卡排序/截断自证：8 个合成样例的非零互异差异，断言降序、恰前 5、并列按 id
  verify_rating_csv_schema.py  评分 CSV 形状白名单自证：6 类坏输入全拒、未知列记录进 run.json
  check_run_artifacts_no_secrets.py  样例 run 凭据扫描：平台 key / GitHub token / Bearer / Authorization / 环境变量名，末行固定 RESULT
  repo_stats.py          仓库体积构成统计（源码/脚本/测试/证据/截图分类计数），末行固定 RESULT
  check_no_network_default.py  默认路径零外连自证（静态：网络模块只在 gateway.py；构造：禁用 socket/ssl/urlopen 后自检仍 exit 0）
evidence/
  shots/                 验收截图 PNG + MANIFEST.txt（每行 文件名 宽x高 字节数 sha256）
tests/            pytest：闸门边界、评分合并、检查器、网关（含真实主链与 TLS 口径）、端到端验收、
                  单文件 HTML、截图清单、退出码、输入加固（恶意 JSON/CSV）、转义唯一入口静态自证
requirements-optional.txt  只给「重渲染截图」用（playwright==1.64.1），CI 与 pytest 都不需要
```

## 3. 依赖（精确口径：运行期零第三方）

分三层，别混着说：

| 层 | 用什么 | 装不装 | 谁需要 |
| --- | --- | --- | --- |
| **运行期**（`ops/evals/*.py`） | **只有 Python 3.11 标准库**（`argparse`、`urllib.request`、`ssl`、`csv`、`json`、`hashlib`、`statistics` 等） | 不需要装任何东西 | 跑评测、出报告、跑全部自证脚本 |
| **测试期**（`tests/`） | `pytest==8.4.2`，唯一一条，钉在 `requirements.txt` | `pip install -r requirements.txt` | 只想跑测试时 |
| **可选**（重渲染截图） | `playwright==1.64.1` + Chromium，在 `requirements-optional.txt` | 验收**不需要**装 | 只有重做 `evidence/shots/*.png` |

口径由脚本证明，不靠嘴说：

```bash
python scripts/check_runtime_deps.py
```

末行 `RESULT: PASS runtime_modules=stdlib only external=0 test_only=pytest files=17`：AST 扫描 `ops/evals/` 全部 17 个模块的顶层
`import`，逐个比对 `sys.stdlib_module_names`（外加包内相对模块），任何第三方 import 立即 FAIL；
同时校验 `requirements.txt` 只有 `pytest`、运行期模块不 import pytest、可选依赖另放一份文件。
所以「运行期标准库唯一」与 `requirements.txt` 里有 pytest **并不矛盾**：前者说的是 `ops/evals` 的 import 集合，
后者只服务测试；`tests/test_runtime_deps.py`（6 条）把这三层钉死，谁往运行期加第三方库都会红。

安装测试依赖：

```bash
python -m pip install -r requirements.txt
```

验收截图的**重渲染**另有一份可选依赖 `requirements-optional.txt`（`playwright==1.64.1` + Chromium），
它既不是运行期依赖也不是测试依赖：

```bash
python -m pip install -r requirements-optional.txt
python -m playwright install chromium
python scripts/render_screenshots.py --write-manifest
```

仓库里已经提交渲染好的 `evidence/shots/*.png`，**验收直接看已提交的 PNG，CI 不需要安装 playwright、
也不需要重渲染**。

## 4. 评测集格式

`evals/datasets/<function>.json`：

```json
{
  "function": "event_plan",
  "dataset_version": "1.0",
  "dimensions": ["relevance", "completeness", "actionability"],
  "samples": [
    {
      "id": "ep-001",
      "input": {"brief": "……", "channel": "……"},
      "expected_points": ["……"],
      "checks": {
        "required_keys": ["title", "agenda"],
        "keywords": ["……"],
        "forbidden": ["……"]
      }
    }
  ]
}
```

- `dimensions` 决定报告里对比哪些评分维度；三个功能的维度各自定义。
- `input` 原样进入 user 消息；`expected_points` 与 `checks` 只作为评分与检查依据，不会进 Prompt。
- 样例 `id` 必须唯一；`checks.keywords` 是「输出文本里应出现的要点」，缺失记检查器 error。
- `channel_copy` 可给 `min_body_chars` 控制正文最短字数；`meeting_summary` 的样例在 `input.sources` 里给出来源 id，引用必须落在其中。

## 5. 模板注册表

`evals/templates/registry.json` 按版本组织，每个版本下按功能给出 `system`、`instructions`、`output_schema` 与 `temperature`：

路径与格式是固定的：仓库内**只有这一份** `evals/templates/registry.json`（v1 与 v2 都写在 `versions` 下，不是每功能一个文件），
顶层字段 `versions.<v1|v2>.functions.<function>.{system,instructions,output_schema,temperature}`；
`--templates` 可覆盖路径，默认取仓库内该文件。文件缺失、JSON 损坏、版本不存在或功能字段缺失都抛 `ConfigError`（退出码 2），
不会静默回退；自检只读这份仓库文件，不联网、不依赖外部服务。

```json
{"versions": {"v1": {"functions": {"event_plan": {"system": "…", "instructions": "…",
  "output_schema": {"title": "str", "agenda": "list[obj]"}, "temperature": 0.2}}}}
```

`output_schema` 的取值是类型名：`str`、`int`、`float`、`list`、`list[str]`、`list[obj]`。Schema 校验只认「字段存在 + 类型合法 + 非空」，与业务检查器分开计数：

- **Schema 合格率**进闸门（低于 98% 判 FAIL）；
- **检查器 error 率**只做趋势观察，不进闸门；
- **引用校验问题数**只对 `meeting_summary` 生效，按问题条数统计：引用 id 必须存在且去重；若输出另带 `citation_quotes`（`{来源 id: 原文片段}`），每条引用还必须给出片段，且片段必须是该来源 `title`/`excerpt` 的精确子串。只给 id 的旧输出仍按 id 级校验放行，这是明确声明的限制（§13）。

差异卡的排序/截断不靠桩自检证明：`scripts/verify_diff_ranking.py` 用 8 个合成样例（4.0 / 3.5 / 3.0 / 2.0 / 2.0 / 0.5 / 0 / 0）直接调 `build_diffs`，断言按差异分降序、恰取前 5、并列按 `sample_id` 升序，并真跑一次 CLI 数报告里的 `data-diff-card`；主对比仍是 `--gateway http`（§1.5）。

## 6. 评分 CSV 格式与合并规则

每个功能两份：`evals/ratings/<function>/rater_a.csv`、`rater_b.csv`。列：

```
sample_id,template_version,dimension,score,veto,comment
```

- `score` 限 1–5；`veto` 为 0/1（也接受 true/yes/是）；`template_version` 留空表示该分数对两个版本都适用，便于写「同一套人工分」的对照。
- **按版本分别读取与合并**：基线、目标各重新 `load_rating_csv` 一次并各自 `merge_ratings`，不复用上一版本的合并结果；`template_version` 留空的行才同时适用于两版。
- 合并按 `(sample_id, dimension)` 取所有评分人的算术平均（保留 6 位小数）；任一人否决即整条否决；veto 计数按版本独立汇总，不共享。
- 分差 **大于 1.0** 记一条评分人分歧（恰好 1.0 不算），分歧明细进报告，不直接改闸门结论。
- 同一文件内重复键、同一评分人对同一键给出两个不同分数、分数越界，均视为数据错误（退出码 2）。
- **形状白名单**：必需列 `sample_id/dimension/score`，可选列仅 §6.1 表里的 6 个；表头重复列、行比表头宽/窄、缺必需列一律拒绝（退出码 2）。`score` 作为 CSV 字符串只接受 `[0-9]+(\.[0-9]+)?`（`1e0`、`+2`、`.5`、`nan`、`inf` 均拒），再校验 1–5。
- **未知列忽略并记录**：白名单外的表头列不进入合并，`load_rating_csv` 在 `RatingTable.dropped_columns` 留档，运行元数据写 `ratings.dropped_columns`（计数），`warnings` 给可读说明；仓库内 8 份 CSV 当前无未知列。
- 这条形状口径由 `scripts/verify_rating_csv_schema.py` 与 `tests/test_input_hardening.py` 覆盖：6 类坏输入全拒、未知列记录进 run.json。

### 6.1 列名与取值范围

| 列 | 必填 | 取值 |
| --- | --- | --- |
| `sample_id` | 是 | 评测集里的样例 id（如 `ep-001`），必须能在该功能的评测集里找到 |
| `function` | 否 | `event_plan` / `channel_copy` / `meeting_summary`；合并版固定包用它区分功能，逐功能文件可省略 |
| `template_version` | 否 | `v1` / `v2`；留空表示该分数对两个版本都适用 |
| `dimension` | 是 | 该功能评测集 `dimensions` 里的维度名，如 `relevance` / `completeness` / `actionability` |
| `score` | 是 | 1–5 的实数，越界或不是数字按数据错误处理（退出码 2） |
| `veto` | 否 | `0` / `1`，也接受 `true` / `yes` / `是`；任一人为 1 即整条否决 |
| `rater` | 否 | 只允许匿名代号 `rater_a` / `rater_b`；列值优先，缺省时用命令行 `--ratings-a/-b` 对应的标签。不得写真实姓名 |
| `note` | 否 | 预定义枚举 `ok` / `borderline` / `missing_citation`（与旧的 `comment` 列等价，`note` 优先），只进合并明细，不影响指标。不得写人名、邮箱、电话、机构名 |

评分 CSV 在仓库里存两种形态，读取逻辑同一套：

- 逐功能两份（默认路径，单测的夹具）：`evals/ratings/<function>/rater_a.csv`、`rater_b.csv`，列里不带 `function`；
- 固定两份（AC1/AC2 与仓库示例运行实际喂进去的输入）：`evals/scorers/rater_a.csv`、`rater_b.csv`，
  是三个功能六份文件按 `event_plan → channel_copy → meeting_summary` 顺序的合并版，多一列 `function`；
  运行时按 `--function` 过滤，别的功能的样例不会进指标表，也不会进分歧表。

固定包用 `evals/scorers/SHA256SUMS` 钉哈希（两行：sha256 + 文件名），在 `evals/scorers/` 下校验：

```bash
cd evals/scorers && sha256sum -c SHA256SUMS
```

每份 360 行 = 20 样例 × 3 维度 × 2 版本 × 3 功能；`tests/test_scorers.py` 同时断言
「固定包与逐功能文件逐行同源」「清单哈希与文件一致」，避免两份数据漂移。
仓库内 8 份 CSV 的 `note`/`comment` 取值统一为 `ok`，`rater` 只出现 `rater_a` / `rater_b`；
这条口径由 `tests/test_scorers.py` 与 `scripts/check_no_pii.py` 双重兜底。

## 7. 闸门与退出码

| 规则 | 阈值 | 边界口径 |
| --- | --- | --- |
| 任一维度均分降幅 | ≤ 0.3 通过 | 降幅恰为 0.3 判 PASS，严格大于才 FAIL（浮点比较只带 1e-12 容差，用于吸收浮点表示误差；0.3 + 1e-9 判 FAIL） |
| 一票否决 | 必须为 0 | 有 1 例否决即 FAIL |
| Schema 合格率 | ≥ 98% 通过 | 恰 98% 判 PASS，严格小于才 FAIL |

三者任一不满足即 `FAIL`，进程退出码 `1`；运行期错误（评测集缺字段、模板缺版本、网关不可恢复错误等）退出码 `2`；
全部通过退出码 `0`。CSV 报告里的 `gate` 字段同时给出逐条检查明细与阈值，便于机器消费。

闸门只吃合并后的指标字典（`dimension_means` / `veto_count` / `schema_pass_rate`），不读评分 CSV：
`tests/test_gate_fixed_scores.py` 直接喂固定分数（relevance 4.0 → 3.5）判 `FAIL`、该维度 `drop=0.5`，
并 monkeypatch `open` 与 `load_rating_csv` 断言零调用，把「指标合并」与「闸门判定」分开证明。

### 7.1 退出码含义

| 退出码 | 含义 | 典型场景 |
| --- | --- | --- |
| `0` | 通过 | 闸门三条规则全部满足，报告里 `GATE: PASS` |
| `1` | 闸门判 FAIL | 某维度均分降幅 > 0.3、有 1 例否决、Schema 合格率 < 98% |
| `2` | 运行错误 | 评测集缺字段或找不到、模板版本不存在、评分 CSV 数据错误、http 模式缺网关地址 / URL 非 http(s) / 本机私网未放行 / 超时越界 / 响应体超限 |

口径细节：

- `python -m ops.evals run` 正常跑完时返回的是本次运行的 `outcome.exit_code`，只会是 `0` 或 `1`，
  与 `run.json` 里的 `exit_code` 字段同值，可以直接当 CI 判据；
- `ops/evals/cli.py` 末尾那句 `return 2` 是**未知子命令**的兜底分支：`build_parser()` 的 subparsers 是
  `required=True`，argparse 在解析阶段就对未知/缺失子命令抛 `SystemExit(2)`，正常路径走不到这一行，
  所以不存在「跑成功了也返回 2」；
- 运行期异常（`EvalError`、`KeyboardInterrupt`、未预期异常）统一返回 `2`，与「闸门 FAIL」明确区分；
- 三个码都用 `tests/test_exit_codes.py` 钉住：成功 `0`、降分 FAIL `1`、评测集缺失 `2`、未知子命令 `SystemExit(2)`。

### 7.2 输入加固：安全模式 + schema 校验

**威胁模型**：评测集、模板注册表、评分 CSV、`run.json`、`gateway_requests.jsonl` 与网关响应都是「仓库外的字节」——
前五类可被本机或协作者改写，网关响应可被错误端点污染。裸 `json.loads` / `csv.DictReader` 会把三件事交给运气：
重复键（`{"score": 5, "score": 1}` 静默取后者）、原型链键（`__class__` / `__proto__` / `constructor` 被原样写进报告或下游模板）、
无界输入（超大文件、超深嵌套、超多键）。统一载入层是 `ops/evals/safeload.py`：

| 防线 | 口径 | 代码 |
| --- | --- | --- |
| 文件字节上限 | 1,000,000 B（JSON 与 JSONL/CSV 同一上限） | `ops/evals/safeload.py:38`、`:288-306` |
| 嵌套深度上限 | 32 层 | `ops/evals/safeload.py:39`、`:183-186` |
| 键总数上限 | 5,000（数组元素同样受限） | `ops/evals/safeload.py:40`、`:187-200` |
| 重复键 | 任意层级出现即拒绝（`object_pairs_hook`） | `ops/evals/safeload.py:276-284` |
| 危险键名 | `__class__` / `__proto__` / `constructor` / `prototype` 等 16 个 + 任意 dunder 键 | `ops/evals/safeload.py:48-68`、`:86-94` |
| JSONL / CSV 行数 | 各 20,000 行 | `ops/evals/safeload.py:41-42` |
| 字段级 schema | 必需键、类型（bool 不算 int）、枚举白名单、数值区间、字符串长度、数组条数、嵌套对象 | `ops/evals/safeload.py:478-588` |
| 未知字段 | 白名单外丢弃，**只累计计数、不记录键名** | `ops/evals/safeload.py:266-273` |

`safe_json_load` 的口径：字节数 / 深度 / 键数上限，任意层重复键拒绝，危险键拒绝，字段级 schema（类型 / 枚举 / 区间 / 长度），白名单外字段丢弃且只计数量；`safe_csv_rows` 对评分 CSV 再做列白名单、`score` 十进制语法与 1–5 区间、`veto` 布尔、版本/功能枚举。两者都把错误翻译成退出码 2（与闸门 FAIL 的 1 区分）。

调用点（`ops/` 与 `scripts/` 已无裸解析，由 `scripts/verify_input_guard.py` 静态扫描兜底）：

- `ops/evals/dataset.py:21` 评测集 → `DATASET_SCHEMA`；
- `ops/evals/templates.py:23` 模板注册表 → `TEMPLATES_SCHEMA`（版本白名单 v1/v2、功能三选一）；
- `ops/evals/ratings.py:70` 评分 CSV → `safe_csv_rows`（列白名单、score 1.0–5.0、veto 布尔、版本/功能白名单）；
- `ops/evals/gateway.py:225` 响应体 → `GATEWAY_RESPONSE_SCHEMA`；`:233` `output` 若是 JSON 字符串再套一层 safe 解析；
- `ops/evals/runner.py:366` `gateway_requests.jsonl` → `safe_jsonl_load`；`:426` 写完 `run.json` 立即用 `RUN_META_SCHEMA` 回读自校验；
- `scripts/verify_determinism.py`、`scripts/demo_downgrade_half.py`、`ops/evals/test_support.py` 的 CSV/JSON 读取同样改走本层。

**拒绝策略**：任一条件不满足即抛 `InputError`（`ops/evals/errors.py:18`，`EvalError` 子类），调用方翻译成
`DatasetError` / `ConfigError` / `GatewayError(invalid_response, 不重试)`，CLI 统一 **退出码 2**（与闸门 FAIL 的 `1` 区分）。
错误信息带字段路径（如 `run.json.dataset_sha256`、`dataset.json.samples[3].checks`），但**不回显危险键名**，
避免把攻击载荷原样写进日志与报告。正常输入（三份评测集、模板注册表、8 份评分 CSV、5 份 `run.json`）照常通过。

可复制的反例演示（真实入口拒绝六类恶意输入 + 静态扫描无裸解析）：

```bash
python scripts/verify_input_guard.py
```

末行：`RESULT: PASS cases=6 bare_json_loads=0 bare_csv_readers=0 files=28`。

## 8. 报告

每次运行在 `evals/runs/<run_id>/` 下产出：

| 文件 | 内容 |
| --- | --- |
| `report.md` | 人读版：运行类型（自检 / 对比）、运行元数据、指标总览（含方向箭头）、维度均分对比、5 例并排（第 4 节）、评分人分歧、逐例结果、闸门判定、网关归集、离线口径 |
| `report.html` | 同一份内容的单文件版：CSS 内联、无外链、无脚本，第 3 节同样 5 张两列网格并排卡片 |
| `results.jsonl` | 逐例结果：输出、Schema/检查器/引用结果、延迟、token、两版评分 |
| `run.json` | 运行元数据：run_id、版本、种子、数据集 sha256、代码版本、耗时、闸门结论、退出码、`gateway` 与 `gateway_mode`（同值，便于脚本断言）、`offline_only` 与 `writeback` 标记 |
| `gateway_requests.jsonl` | 逐次请求的请求体与响应元信息（不含密钥），用于核对归集码与用量 |

`run_id` 默认为 `<function>-<target>-vs-<baseline>-<UTC 时间>-s<seed>`，目录已存在时自动追加 `-2`、`-3`，不会覆盖旧运行。
`--run-id` 可指定固定名字，便于在验收脚本里断言路径。

仓库里有两份桩运行样例（`--gateway stub`，评分输入 `evals/scorers/rater_a.csv` 与 `rater_b.csv`；`run.json` 里
`gateway=stub`、`ratings` 两项正好指向这两份 CSV）：

- `evals/runs/ac3-demo/`：event_plan 的 v2 vs v1 对比。`run.json` 的 `run_type=comparison`，报告顶部写
  「运行类型：对比（v1 → v2）」，第 3/4 节按差异分取前 5 例左右并排（`data-diff-card` 5 处、`<script>` 0 处、
  无 http(s):// 外链），左右两栏是不同版本的输出；
- `evals/runs/selfcheck-demo/`：event_plan 的 v1 vs v1 自检。渲染能力与「是否存在差异」是两件事：自检同样渲染
  5 张并排卡片（同一份输出左右并排），卡片标题写「自检 · 基线=目标 · 差异分 0.00」，差异点列表写
  「（同版本，无差异点）」，报告顶部写「运行类型：自检（基线=目标，v1）」。

也就是说，自检报告不会因为差值为 0 就少渲染卡片，也不会为了凑截图伪造差异：两张卡片左右内容逐字节相同。

### 8.1 验收截图（已提交进仓库，可直接点开核对）

| 文件 | 内容 | 宽x高 / 字节数 |
| --- | --- | --- |
| `evidence/shots/ac3-diffs-paired.png` | ac3-demo 第 3 节「差异最大的 5 个样例」5 张并排卡片：左栏 `基线 v1`、右栏 `目标 v2` | 1416x4862 / 386491 B |
| `evidence/shots/selfcheck-cards.png` | selfcheck-demo 第 3 节自检并排卡片（同版，左右逐字节相同） | 1416x4415 / 361772 B |
| `evidence/shots/report-full.png` | ac3-demo 整页版式总览（页头 + 指标 + 卡片 + 闸门） | 1400x8072 / 591983 B |

三张图都由已提交的 `report.html` 离线渲染（`scripts/render_screenshots.py`），页面内容与浏览器里双击打开
完全一致，没有额外注入样式；宽 1180px 的卡片区用 1.2x 像素密度放大到 1416px，保证并排文字可读。

`evidence/shots/MANIFEST.txt` 记了每张图的 `文件名 宽x高 字节数 sha256`，可用一条命令核对：

```bash
python scripts/check_screenshots.py
```

```
  ac3-diffs-paired.png  1416x4862  386491 B  sha256=b1dd8b3ac5d5  OK
  selfcheck-cards.png  1416x4415  361772 B  sha256=bbd53b19f4de  OK
  report-full.png  1400x8072  591983 B  sha256=7ebb46a04143  OK
RESULT: PASS pngs=3 min_width=1400 total_bytes=1340246 manifest=ok
```

宽度下限 1400px，字节数与哈希都要和清单一致；重渲染需要 playwright + Chromium，见第 3 节的可选依赖。

### 8.2 转义唯一入口与 CSP

HTML 报告里所有外部文本只走两个函数：`report.py:361 _esc()`（文本节点，`html.escape(..., quote=True)`）
与 `report.py:373 _attr()`（属性值，白名单 + 越界回退常量 `unknown`），整数另走 `_int_text()`（`:385`）。
`render_html()` 内没有 f-string，也没有把外部变量直接拼进字符串的路径，统一是 `"…" + _esc(x) + "…"` 形态。

口径一句话：**所有动态文本（文本节点与属性）必经唯一 `_esc` / `_attr` 转义入口**，没有拼接旁路；评分 CSV 的列 / 类型 / 范围另由 §6.1 的形状白名单校验。

两道硬防护：

- `<head>` 输出 CSP meta（常量在 `report.py:69`，插入在 `:408`）：
  `default-src 'none'; script-src 'none'; style-src 'unsafe-inline'; img-src data:; font-src data:; connect-src 'none'; frame-src 'none'; object-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'`。
  即使将来某处漏转义，浏览器也不会执行脚本、不会发起网络请求；
- 静态自证脚本 `scripts/check_escape_choke_point.py`：对 `ops/evals/report.py` 做 AST 扫描，断言
  `html.escape` 只出现在 `_esc` / `_attr` 两个 choke point 内且 `quote=True`、`render_html` 内无 f-string、
  `add(...)` 里每个动态节点都在 `_esc/_attr/_int_text` 的实参链上、`_attr` 的白名单是模块级冻结集合且只含短 token。

```bash
python scripts/check_escape_choke_point.py
```

末行：`RESULT: PASS file=ops/evals/report.py escape_sites=3 attr_slots=5 dynamic_slots=0 unescaped=0 fstrings=0`。
反例（字符串拼接旁路、f-string 旁路、在 `_esc` 之外调用 `html.escape`）必须 FAIL，由
`tests/test_report_escape_choke_point.py` 钉住；注入串（`<script>`、`<img src=x onerror=…>`、属性截断）
被转义且 HTML 中无可执行标签，由 `tests/test_input_hardening.py` 与 `tests/test_html_escaping.py` 双重覆盖。

### 8.3 Markdown 侧的独立净化入口

HTML 有 `_esc`，Markdown 有对称的 `report.py:119 _md_text()`：所有进入 `report.md` 的动态文本
（sample_id、输入摘要、差异点、run 元数据、维度/指标名、评分人显示名）都必须经过它。
它做三件事：把换行压成空格；把 Markdown/HTML 构造字符（反斜杠、反引号、`*`、`_`、`[`、`]`、`|`、`!`、`#`、`(`、`)`、`~`）
逐字加反斜杠；把 `<` / `>` 换成 `&lt;` / `&gt;` 实体，并打断 URL scheme（`javascript\:`、`http\:\/\/`），
因此裸文本里不再出现可执行的 `<script`、图片语法 `![`、`javascript:` 或 `://` 外链。

JSON 输出块用动态围栏 `report.py:151 _fence()`：取内容里最长的连续 `~` 序列长度 + 1（最少 3），
所以生成内容即便含 `~~~~~~~` 也无法提前闭合代码块（`report.py:318` / `:326`）。
静态自证脚本对 6 份已提交报告做扫描，并校验每对围栏闭合：

```bash
python scripts/check_markdown_safety.py
# RESULT: PASS files=6 injections=0 fences=60 balanced=60
```

注入用例（`<script>`、`![x](https://…)`、`[click](javascript:…)`、含 7 个波浪线的 JSON）由
`tests/test_markdown_safety.py` 渲染后断言：围栏外危险串为 0、围栏成对、JSON 仍在更长的围栏内。

## 9. 网关：真实客户端与桩

两者实现同一接口 `generate(call) -> GatewayResponse`。**默认是 stub，不联网**；真实客户端必须显式写 `--gateway http`，
没有任何环境变量能把默认模式静默切成联网（`OPS_EVAL_GATEWAY_MODE` 已废弃，CLI 不再读取，由 `tests/test_gateway_hardening.py` 钉住）。

- **桩（默认）**：不联网，按 `(seed, function, 模板版本, 样例 id)` 生成确定性输出，并模拟两版模板的差异（v2 补齐要点、修正引用、补全动作项字段），用于离线回归与自检。
- **真实客户端**：POST `{base_url}/v1/generate`，`urllib.request` 实现，超时/连接错误/5xx/429 按指数退避重试，`Retry-After` 优先；400 一类错误不重试。

所有请求体都带归集码 `feature_code=ops.eval`，并在 `metadata.billing_feature`、`tags[0]` 与请求头 `X-Feature-Code` 上重复标注，避免网关侧按功能统计时漏记。API Key 只从环境变量 `OPS_EVAL_GATEWAY_KEY` 读取，放在 `Authorization` 头里，不落盘、不进报告。

TLS 与代理口径（完整说明见 `docs/gateway.md`，自证见 `scripts/check_tls_policy.py`）：

- **TLS 默认校验且不可关闭**：`UrllibTransport` 默认用 `ssl.create_default_context()`，按系统 CA 校验证书链与主机名（`verify_mode = CERT_REQUIRED`、`check_hostname = True`）；代码里没有 `verify` 参数，也没有任何关闭证书校验或主机名校验的常量、开关。
- **信任锚三种口径，逐层收紧、可叠加**（`docs/gateway.md` 有完整对照）：
  1. **默认：系统 CA**——不传任何开关，走系统信任库；
  2. **固定可信包 `--ca-bundle <PEM>`**（env `OPS_EVAL_CA_BUNDLE`）——`ssl.create_default_context(cafile=<PEM>)` 之后**不再** `load_default_certs`，只信这一份 PEM，不叠加系统 CA；适合私有部署只信自家 CA 的场景。文件不存在/不是合法 PEM → `GatewayError(kind="config")`、退出码 2，绝不静默降级成「不校验」；
  3. **指纹钉扎 `--pin-sha256 <hex[,hex…]>`**（env `OPS_EVAL_PIN_SHA256`，逗号分隔）——TLS 握手完成后取**叶证书 DER** 算 SHA-256，与允许列表逐一比对（小写 hex，可带 `sha256:` 前缀）；不匹配立即 `GatewayError(kind="tls")` 并关闭连接。钉扎是**叠加**在 CA 校验之上的第二道锁，不是替代品：系统 CA 与固定可信包都照常生效。
  两个开关都只在 `--gateway http` 下有意义；`--gateway stub`（默认）传了会**直接报错**（`ConfigError`，退出码 2），而不是静默忽略——避免「以为钉扎了其实没联网」。
- **代理默认跟随环境变量、可显式关闭**：默认 `trust_env_proxy=True` 读取 `http_proxy` / `https_proxy` / `no_proxy`；`trust_env_proxy=False` 时用 `ProxyHandler({})`，请求不经过任何环境代理，避免环境代理把网关流量引到意外出口。
- **凭据只进请求头**：`credential` 只写 `Authorization`，请求体与 `gateway_requests.jsonl` 都不出现密钥。

环境变量：

| 变量 | 作用 |
| --- | --- |
| `OPS_EVAL_GATEWAY_URL` | 真实网关地址（http 模式必填，也可用 `--gateway-url`） |
| `OPS_EVAL_GATEWAY_KEY` | 真实网关密钥（仅内存使用） |
| `OPS_EVAL_MODEL` | 请求体里的模型名（默认 `ops-eval-model`） |
| `OPS_EVAL_TIMEOUT` / `OPS_EVAL_RETRIES` | 单次超时秒数（0.1–60）与重试次数 |
| `OPS_EVAL_CA_BUNDLE` | 固定可信包 PEM 路径（等价 `--ca-bundle`，只用该包、不叠加系统 CA） |
| `OPS_EVAL_PIN_SHA256` | 叶证书 SHA-256 允许列表，逗号分隔（等价 `--pin-sha256`） |

### 9.1 攻击面收敛：地址白名单、响应/超时上限、不可关闭的 TLS

真实客户端只在显式 `--gateway http` 时构造，且构造前先过地址策略（`ops/evals/gateway.py` 的
`validate_gateway_url`），运行中再过体积/时间上限：

| 防线 | 口径 | 拒绝方式 |
| --- | --- | --- |
| 协议 | 只允许 `http` / `https` | `file://`、`ftp://`、`data:` 等一律 `GatewayError(kind="config")`，退出码 2 |
| URL 凭据 | 禁止 `https://user:secret@host` 内嵌账号密码 | 配置错误（凭据只能走 `OPS_EVAL_GATEWAY_KEY` 环境变量） |
| 本机/私网 | 默认拒绝回环名、回环地址、RFC1918 私有网段、链路本地地址与 IPv6 ULA（字面量判断） | 联调必须显式 `--allow-private-network`；不做 DNS 解析（避免解析本身产生网络 I/O 与 DNS rebinding） |
| 响应体 | 上限 2 MiB（`MAX_RESPONSE_BYTES`）；声明 `Content-Length` 超限直接拒，实际读取多读 1 字节判超限 | `GatewayError(kind="invalid_response")`，**不重试** |
| 超时 | 0.1 s ≤ timeout ≤ 60 s，且必须是有限数 | 越界/NaN/∞ 在构造时即拒绝，退出码 2 |
| TLS（默认） | 系统 CA：`CERT_REQUIRED` + 主机名校验 | 代码里没有 `verify` 参数、没有关闭校验的开关 |
| 固定可信包 | `--ca-bundle` 只用该 PEM、不叠加系统 CA；文件缺失/非法 → `kind="config"` | 退出码 2，不降级 |
| 指纹钉扎 | `--pin-sha256` 握手后比对叶证书 SHA-256；不匹配 → `kind="tls"` | 立即断开，不重试 |

反例自证（≥5 类，真实入口）：

```bash
python -m pytest -o addopts= -q tests/test_gateway_hardening.py
```

末行 `22 passed`：拒绝 `file://` / `ftp://` / `data:`、拒绝 URL 内嵌凭据、默认拒绝 9 个本机/私网地址、
显式开关放行、公网 https 接受并规范化、响应体 MAX+1 拒且只请求 1 次、timeout 0/-1/60.5/NaN 拒绝、
CLI 默认 stub 且环境变量 `OPS_EVAL_GATEWAY_MODE=http` 无效。

TLS 三层与指纹钉扎的真实入口反例（17 条，全程不联网）：

```bash
python -m pytest -o addopts= -q tests/test_gateway_tls_hardening.py
```

末行 `17 passed`：`normalize_pins` 拒非法指纹（长度不对 / 非 hex / 空串）、接受带 `sha256:` 前缀的小写 hex、
指纹匹配放行、不匹配抛 `GatewayError(kind="tls")`、没配钉扎时行为与原来一致、`PinnedHTTPSHandler` 确实装进 opener、
`ca_bundle` 不存在抛 `kind="config"`、`create_default_context` 收到 `cafile`、stub 模式传任一开关都报错、http 模式透传、
CLI 逗号解析、源码里不存在跳过校验的开关。

静态口径自证（`check_tls_policy.py` 已扩展到钉扎）：

```bash
python scripts/check_tls_policy.py
```

末行 `RESULT: PASS file=ops/evals/gateway.py cert_none=0 unverified_context=0 verify_false=0 check_hostname_false=0 verify_attr=absent default_verify=required proxy_switch=present ca_bundle=present pin_sha256=present pin_enforced=tls ca_bundle_missing=rejected`。

默认路径零外连的静态 + 构造自证：

```bash
python scripts/check_no_network_default.py
```

末行 `RESULT: PASS checks=11 network_calls=0`：网络模块只允许出现在 `gateway.py`；CLI 默认 `stub`；
把 `socket.connect` / `ssl.wrap_socket` / `urllib.request.urlopen` / `HTTPConnection.connect` 全部替换成抛错后，
默认自检仍然 `exit 0`。

## 10. 离线口径（不产生业务副作用）

- 只读评测集、模板、评分 CSV；只写 `evals/runs/` 下的一次运行目录。
- 不写任何业务库表、不发业务消息、不改线上模板；`run.json` 里固定声明 `"offline_only": true`、`"writeback": false`。
- 网关侧只统计 token 用量，归集码固定为 `ops.eval`，与业务调用区分。
- 固定随机种子与样例顺序，重跑同一份输入得到逐字节一致的 `results.jsonl`（唯一例外是延迟与耗时）。
- 样例 run（§1.3 的 6 个目录）只含 `seed=42` 与虚构数据，不含任何凭据；密钥只从环境变量读取，
  `scripts/check_run_artifacts_no_secrets.py` 对 `evals/runs` 全量扫平台 key、GitHub token、`Bearer`、`Authorization`
  与环境变量名，末行固定 `RESULT: PASS runs=6 files=30 hits=0 patterns=5`。

### 10.1 单文件 HTML 的离线性（可离线双击打开）

`evals/runs/*/report.html` 是**自包含单文件**：

- 样式全部写在页内 `<style>` 里（每份正好 1 段内联样式），没有外部 CSS；
- 没有 `<script>`，页面不执行任何脚本；
- 没有 `<link>`、没有 `src=`，不引用任何外部资源（图片、字体、脚本、iframe 都没有）；
- 没有任何 `http://` / `https://` / `//cdn` 网络地址（协议相对地址也算），也没有 `@import`；

所以把单份 `report.html` 拷到任意目录、断网双击就能正常显示，不需要起 HTTP 服务，更不会回连本机端口。

自证命令（纯标准库，扫 `evals/runs/*/report.html`，逐份打印 `style/external_refs/scripts`）：

```bash
python scripts/check_report_offline.py
```

```
  evals/runs/ac3-demo/report.html  29498 B  style=1 external_refs=0 scripts=0  OK
  evals/runs/selfcheck-demo/report.html  24510 B  style=1 external_refs=0 scripts=0  OK
RESULT: PASS files=6 external_refs=0 scripts=0 styles_inline=6
```

命中任一条即退出 1，并逐条列出 `文件:标记 x次数`；这条口径同时由 `verify_determinism.py` 第 6 项与
`tests/test_report_offline.py` 兜底（含「塞一个外部脚本」「去掉 `<style>`」两个反例）。

## 11. 测试

```bash
python -m pytest
```

覆盖：闸门三条规则的边界（恰 0.3 / 恰超 0.3、恰 98% / 低于 98%、否决 1 例）、评分 CSV 合并与分歧阈值、检查器各分支、网关重试与错误分类、请求体归集码，以及端到端验收：

- 自检 `v1 vs v1`：退出码 0，各维度差值全为 0；报告仍渲染 5 张自检并排卡片，左右输出逐字节相同；
- 指定 `relevance` 整体下调 0.5：`tests/test_downgrade_half_point.py` 断言 `evaluate` 判 FAIL、该维度 `drop=0.5`、只有这一条维度检查失败，并走完整 CLI 断言退出码 1（不是 0、不是 2）；同文件的边界用例覆盖「0.3 恰 PASS」「0.3 + 1e-9 FAIL」；
- 对比报告里差异最大的 5 例并排展示且左右不同，HTML 为单文件且无外链；
- 每次请求的 `feature_code` 均为 `ops.eval`。
- 真实网关主链：`tests/test_real_gateway_pipeline.py` 用 `HttpGateway` + 注入的假 Transport 跑完整 runner
  （请求体、`_parse`、评分合并、闸门、差异、报告），断言归集码 `ops.eval`、两名评分人均值、relevance 降 0.5 →
  FAIL 且退出码 1、差异卡片 5 张；同版本 v1 vs v1 在真实客户端路径上差值仍为 0。桩自检仍保留
  （`test_stub_selfcheck_*`），两类用例靠前缀区分。
- 传输安全：`tests/test_gateway_transport_security.py` 覆盖默认 CA 校验（`CERT_REQUIRED` + 主机名校验）、
  `ca_bundle` 构造 context、CA 文件缺失/损坏抛 `GatewayError(kind="config")`、`trust_env_proxy` 开关，
  以及「不存在跳过校验的属性或参数」。
- 评分 CSV 固定包与逐功能文件逐行同源、`SHA256SUMS` 清单与文件哈希一致；`note`/`comment` 只含预定义枚举、
  `rater` 只有匿名代号（`tests/test_scorers.py`）；`scripts/check_no_pii.py` 扫全仓库文本，PII 命中为 0。
- 单文件 HTML 离线自证：`evals/runs/*/report.html` 无脚本、无外链、样式内联，自称脚本末行 `RESULT: PASS`；
  塞一个外部脚本、去掉 `<style>` 两个反例必须被判 FAIL（`tests/test_report_offline.py`）；
- 验收截图：`evidence/shots` 的三张 PNG 宽度 ≥ 1400，尺寸 / 字节数 / sha256 与 `MANIFEST.txt` 一致。
  清单被改坏时必须报差异（`tests/test_screenshots.py`）；
- 退出码契约：成功 `0`、闸门 FAIL `1`、运行错误 `2`、未知子命令 `SystemExit(2)`（`tests/test_exit_codes.py`）
  对应本文第 7.1 节的表。
- 输入加固：`tests/test_input_hardening.py`（27 条）覆盖重复键（顶层/嵌套）、`__class__` / `__proto__` /
  `constructor` / dunder 注入、超深嵌套、超多键、超大文件、分数越界、坏表头 / 列数不符、坏 `run.json`
  （缺字段 / 类型错 / 枚举越界 / 哈希长度）、未知字段只计数、危险键名不进错误信息与统计，以及三份评测集、
  模板注册表、5 份 `run.json` 正常通过；报告侧断言 CSP meta 存在、注入串被转义。
- 转义唯一入口：`tests/test_report_escape_choke_point.py`（4 条）用真实 `report.py` 断言 PASS，
  并用拼接旁路 / f-string 旁路 / choke point 外调用 `html.escape` 三个反例断言必须 FAIL。
- 输入加固脚本自证：`scripts/verify_input_guard.py` 末行 `RESULT: PASS cases=6 bare_json_loads=0 bare_csv_readers=0 files=<n>`；
  转义入口脚本自证：`scripts/check_escape_choke_point.py` 末行 `RESULT: PASS file=ops/evals/report.py escape_sites=3 … unescaped=0 fstrings=0`。
- 自检判别力（变异用例）：`tests/test_selfcheck_detects_regression.py`（9 条）把闸门、指标聚合、评分合并（注入否决）、
  Schema 检查器、桩输出、自检差异卡片逐项改坏，断言同一条自检命令必须 `exit 1` 或按运行错误退出；
  另有「改 seed 输出必须变化」「v2 vs v1 必须出现非零差异分」两条有界性质。
- 网关攻击面：`tests/test_gateway_hardening.py`（22 条，含参数化）覆盖非 http(s) 协议、URL 内嵌凭据、
  9 个本机/私网地址默认拒绝、显式白名单放行、响应体上限、超时上下限、CLI 默认 stub 且环境变量不能开网。
- 样例运行目录可复现：`tests/test_sample_runs.py`（7 条）真跑 `reproduce_samples.py` 与 `check_sample_runs.py`，
  并用 `.gitignore` 规则表断言「本地临时 run 必须被忽略、6 个入库样例必须不被忽略」；
  断言退出码 0 与末行固定字段；核对 6 个目录都在、每目录 5 个文件、README §1.3 的表把 6 个 run_id 全列出；

  并把整棵树拷到临时目录、改掉一个 `results.jsonl` 字节，断言复现脚本必须 `RESULT: FAIL` + 退出 1（证明比对不是恒过）。
- TLS 指纹钉扎与固定可信包：`tests/test_gateway_tls_hardening.py`（17 条）覆盖 `normalize_pins` 非法值、
  指纹匹配/不匹配（不联网，用假 socket 喂 DER）、`PinnedHTTPSHandler` 注入、`ca_bundle` 缺失、stub 模式拒绝两个开关、
  http 模式透传、CLI 逗号解析，以及源码里不存在跳过校验的开关。
- 运行期依赖三层：`tests/test_runtime_deps.py`（6 条）断言 `check_runtime_deps.py` 末行、`requirements.txt` 只有 pytest、
  `ops/` 不 import pytest、第三方 import 会被识别、stdlib 判定可用。
- 均分可复算：`tests/test_score_math.py`（3 条）跑 `check_score_math.py` 断言末行与三个算式合计；
  另断言分母 = 20 × 2、最小刻度 0.5/40 = 0.0125，以及「rater_b relevance 全部 -0.5 → 合并均分 -0.25」。
- Markdown 注入：`tests/test_markdown_safety.py`（2 条）渲染恶意上下文后断言围栏外无 `<script` / `![` / `javascript:` / `://`，
  且 `check_markdown_safety.py` 对已提交报告末行 PASS。
- 波动判别力：`tests/test_variance_robustness.py`（5 条）断言抖动网关同键两跑逐字节相同、换 seed/样例必须变化，
  同模板 12 seed 之一仍恒 0，v2 relevance -0.5 在抖动下仍 `FAIL` + 退出 1 + 理由含 `0.500`，对抗文本渲染无裸 `<script`；
  另真跑 `verify_variance_robustness.py` 断言末行固定字段。
- 主 CLI 非桩对比：`tests/test_cli_http_compare.py`（4 条）真跑 `scripts/verify_cli_http_compare.py` 并断言末行；
  假模型只按 Prompt 判定 v1/v2（输出差异只能来自模板文本）；http v1 自检 20 次请求、三维差值 0.00、PASS；
  http v2-vs-v1 40 次请求、三维差值均大于 0、20/20 样例输出不同、`feature_code` 全为 `ops.eval`。
- 差异卡排序/截断：`tests/test_diff_ranking.py`（2 条）用合成 8 例非零互异差异断言降序、恰取前 5、并列按 `sample_id`、0 差异不进卡；
- 评分 CSV 形状：`tests/test_input_hardening.py` 新增 7 条（6 个非十进制 `score` 参数化 + 未知列留档），断言坏输入全拒、未知列进 `RatingTable.dropped_columns`。
- 闸门/合并分离：`tests/test_gate_fixed_scores.py`（2 条）不经 CSV 直接构造合并后固定分数，relevance 4.0 → 3.5 判 FAIL、`drop=0.5`，
  并断言 `open` 与 `load_rating_csv` 零调用；相同分数同路径判 PASS。
- 样例 run 无凭据：`tests/test_run_artifacts_no_secrets.py`（2 条）跑 `scripts/check_run_artifacts_no_secrets.py`，
  仓库内 `evals/runs` 末行 `RESULT: PASS … hits=0`；注入 `cph_` / `Authorization` 的临时目录必须 `RESULT: FAIL` 且退出 1。
- 按版本评分与逐样本配对：`tests/test_version_ratings_pipeline.py`（3 条）计数 `load_rating_csv` / `merge_ratings`，
  断言 v1 / v2 各读一次两份 CSV、只有 `a-1/relevance` 下调时 delta 由该样本贡献、veto 0→1 且版本独立、v1-vs-v1 同 CSV 仍零差异。
- 引用片段精确匹配：`tests/test_checks.py` 新增 2 条，`citation_quotes` 精确命中 source 文本时 PASS，跨来源 / 缺片段 / 孤立片段必须报问题。

当前共 238 条用例（`python -m pytest -o addopts= -q` 全绿；r11 143 + r12 31 + r13 29 + r14 5 + r15 5 + r16 5 + r17 9 + r18 4 + r19 2 + r20 5：
样例目录 6 + TLS 钉扎 17 + 依赖口径 6 = 29，r14 均分复算 3 + Markdown 注入 2 = 5，r15 波动判别力 5，
r16 主 CLI 非桩对比 4 + 样例目录 .gitignore 边界 1，r17 差异排序 2 + 评分 CSV 形状 7，r18 闸门固定分数 2 + 样例 run 凭据 2，r19 默认 CLI 版本感知 2，r20 按版本评分 3 + 引用片段 2；另有 1 条离线自证断言随 `check_report_offline.py`
新末行同步更新，不新增用例）。

### 11.1 仓库体积构成（236 个文件，约 2.74 MiB）

体积主要来自**验收截图**与**样例运行产物**，不是隐藏逻辑。统计脚本只读遍历仓库（跳过 `.git` 与缓存目录）：

```bash
python scripts/repo_stats.py
```

本轮 r20 实测（`git ls-files` 口径 236 个文件 / 2,869,724 B；下表为按路径分类后的取整值，与远端 codeload
复拉的文件数、总字节数一致）：

| 类别 | 文件数 | 字节数（约） | 说明 |
| --- | --- | --- | --- |
| 源码 `ops/` | 18 | 143 KiB | 运行器本体（含 safeload、gateway 加固、TLS 钉扎、Markdown 净化） |
| 脚本 `scripts/` | 24 | 172 KiB | 自证/演示脚本（r20 新增 verify_version_pipeline） |
| 测试 `tests/` | 30 | 146 KiB | pytest 夹具与用例（r20 新增按版本评分 3 条） |
| 证据日志 `evidence/` | 109 | 108 KiB | 文本日志 + 截图 MANIFEST，逐条可 grep（r20 新增 3 份） |
| 截图 `evidence/shots` | 3 | 1.28 MiB | 3 张验收 PNG（约 48%） |
| 文档 | 9 | 164 KiB | README / docs |
| 数据（JSON/CSV/TXT） | 21 | 132 KiB | 评测集、模板、评分、清单 |
| 其他 | 22 | 628 KiB | `evals/runs/` 的样例 HTML 报告与 JSONL |
| **合计** | **236** | **约 2.74 MiB** | 不含 `.git` / `__pycache__` / `.pytest_cache` |

按占比看：纯代码（源码 + 脚本 + 测试）72 个文件 / 472,647 B，占 **16.5%**；三张验收 PNG 一项就占 **46.7%**，
`evals/runs/` 的样例报告产物再占 22.4%——加上证据日志，**约 73.0% 的体积是证据与样例输出**，运行逻辑本身 146,503 B。
r20 相对 r19 净增 5 个文件 / 30,804 B（1 个测试文件 + 1 个自证脚本 + 3 份 evidence 日志）。
没有二进制依赖、没有打包产物、没有第三方运行期库（`requirements.txt` 只有 pytest）。

末行固定：`RESULT: PASS files=<n> bytes=<n> source=... tests=... evidence_logs=... screenshots=...`。

## 12. 复现报告样例

不带 `--run-id` 时目录名就是「功能-目标版本-vs-基线版本-UTC 时间-s种子」，所以下面四条命令**每次都会生成新目录**：

```bash
python -m ops.evals run --function event_plan --template-version v2 --baseline v1 --seed 42
python -m ops.evals run --function channel_copy --template-version v2 --baseline v1 --seed 42
python -m ops.evals run --function meeting_summary --template-version v2 --baseline v1 --seed 42
python -m ops.evals run --function event_plan --template-version v1 --baseline v1 --seed 42
```

前三条是对比样例，最后一条是自检（差值为 0、闸门 PASS，报告仍出 5 张同版并排卡片）。
仓库里**已提交的 6 个目录**（含 `selfcheck-demo` / `ac3-demo` 两个固定名）用 §1.3 的表原位复现，
它们的时间戳是历史命名，不复现到新目录。

### 12.0 四步批量复现 + 均分复算（可直接复制，逐条给预期末行）

```bash
python -m pip install -r requirements.txt   # Requirement already satisfied: pytest==8.4.2
python scripts/reproduce_samples.py         # RESULT: PASS runs=6 identical=6 html=6 results=6 requests=6   (EXIT 0)
python scripts/check_sample_runs.py         # RESULT: PASS run_dirs=6 html=6 diff_cards=5 exit_codes_ok=6  (EXIT 0)
python scripts/check_report_offline.py      # RESULT: PASS run_dirs=6 files=6 external_refs=0 scripts=0 styles_inline=6  (EXIT 0)
python scripts/check_score_math.py          # RESULT: PASS dimensions=3 samples=20 raters=2 scores=40 means=3.55,3.48,3.50 report=match  (EXIT 0)
```

四步全绿表示：6 个样例目录都能从当前代码逐字节重放、结构自洽、报告仍满足单文件离线口径；
最后一条把第 3 节均分从评分 CSV 复算回 3.55 / 3.48 / 3.50（分母 40 条评分、刻度 0.0125）。
只看确定性（更快，两次运行比对）则用：

```bash
python -m ops.evals run --function event_plan --template-version v1 --baseline v1 --seed 42
python scripts/verify_determinism.py
```

预期末行依次为 `[ops.evals] html: evals/runs/event_plan-v1-vs-v1-<UTC 时间>-s42/report.html`（其前一行 `GATE: PASS exit=0`）、
`RESULT: PASS runs=2 identical=2 selfcheck_pass=1 downgrade_fail=1 cards=5 pii_pass=1 offline_pass=1 shots_pass=1`。
口径推导（桩输出从哪来、差值恒 0 的前提、http 模式为何不成立）见 `docs/determinism.md`。

### 12.1 仓库内示例运行（AC3 截图来源）

```bash
python -m ops.evals run --function event_plan --template-version v2 --baseline v1 --gateway stub --seed 42 \
  --ratings-a evals/scorers/rater_a.csv --ratings-b evals/scorers/rater_b.csv \
  --out evals/runs --run-id ac3-demo
```

期望：`GATE: PASS`、退出码 0；`evals/runs/ac3-demo/report.html` 里 `data-diff-card` 出现 5 次、`<script>` 0 次、无 http(s):// 外链。

这份运行的渲染结果就是 `evidence/shots/ac3-diffs-paired.png`（第 3 节 5 张并排卡片，左基线 v1 / 右目标 v2）
与 `evidence/shots/report-full.png`（整页）；`12.3` 的自检运行对应 `evidence/shots/selfcheck-cards.png`。

### 12.2 确定性自证

```bash
python scripts/verify_determinism.py                  # 结果打到标准输出
python scripts/verify_determinism.py --log det.log    # 同时落一份日志（相对路径按仓库根解析）
```

脚本只用标准库，自己在临时目录起两次运行：

1. 同一输入（event_plan，v2 vs v1，评分输入固定包）连跑两次：`results.jsonl` 逐字节相同；
   `report.md` / `report.html` 去掉 run_id 与时间戳后逐字节相同；两次退出码都是 0；
2. v1 vs v1 自检：每个维度的 delta 都是 `0.00`，`GATE: PASS`、退出码 0；
3. 由固定包派生的降分 CSV（v2 的 relevance 全部改成同一样例 v1 分数减 0.5）：退出码 1、`GATE: FAIL`，理由里给出维度名与降幅；
4. 仓库内 `evals/runs/ac3-demo/report.html`：5 张并排卡片、无脚本、无外链；
5. 调用 `scripts/check_no_pii.py`：退出码 0、末行 `RESULT: PASS files=<n> hits=0 html_scripts=0`；
6. 调用 `scripts/check_report_offline.py`：单文件 HTML 无外链、无脚本、样式内联，
   末行 `RESULT: PASS files=<n> external_refs=0 scripts=0 styles_inline=<n>`；
7. 调用 `scripts/check_screenshots.py`：`evidence/shots` 的 PNG 宽度 / 字节数 / sha256 与清单一致，
   末行 `RESULT: PASS pngs=3 min_width=1400 total_bytes=1340246 manifest=ok`。

末行固定为（可直接 grep）：

```
RESULT: PASS runs=2 identical=2 selfcheck_pass=1 downgrade_fail=1 cards=5 pii_pass=1 offline_pass=1 shots_pass=1
```

### 12.3 自检样例运行（同版并排卡片）

```bash
python -m ops.evals run --function event_plan --template-version v1 --baseline v1 --gateway stub --seed 42 \
  --ratings-a evals/scorers/rater_a.csv --ratings-b evals/scorers/rater_b.csv \
  --out evals/runs --run-id selfcheck-demo
```

期望：`GATE: PASS`、退出码 0；`evals/runs/selfcheck-demo/report.html` 里 `data-diff-card` 出现 5 次、
`data-run-type="self-check"`，5 张卡片左右两栏是同一份输出，差异点列表为「（同版本，无差异点）」。

### 12.4 指定维度下调 0.5（AC2 点名用例）

```bash
# 1) 点名单测：只跑这一个文件（5 条用例）
python -m pytest tests/test_downgrade_half_point.py

# 2) 完整流程演示：降分 CSV -> 批跑 -> 闸门 -> 报告 -> 退出码
python scripts/demo_downgrade_half.py --log evidence/ac2-downgrade-half.log
```

期望输出：

```
# 1) python -m pytest tests/test_downgrade_half_point.py
5 passed

# 2) python scripts/demo_downgrade_half.py --log evidence/ac2-downgrade-half.log
[ops.evals] dim relevance=3.05 baseline=3.55 delta=-0.50
[ops.evals] GATE: FAIL exit=1
[ops.evals] reason: 维度 relevance 均分下降 0.500，超过阈值 0.30
RESULT: PASS downgrade=0.5 dimension=relevance gate=FAIL exit_code=1
```

单测要点（`tests/test_downgrade_half_point.py`）：

- `test_relevance_half_point_downgrade_fails_gate`：relevance 4.0 → 3.5，`evaluate` 返回 `passed=False`、`status="FAIL"`、`reasons` 含 `relevance` 与 `0.500`，该维度检查项 `drop=0.5`、`status="fail"`；
- `test_half_point_downgrade_fails_only_that_dimension`：同一输入只有 relevance 失败，其余维度仍 pass；
- `test_half_point_downgrade_end_to_end_exit_code_one`：从 `evals/ratings/event_plan/` 派生降分 CSV，调 `ops.evals.cli.main` 跑完整流程，断言退出码 `1`、`run.json` 里 `gate.status="FAIL"`、`report.md` 含「结论：**FAIL**」；
- `test_drop_exactly_at_limit_still_passes` / `test_drop_limit_plus_one_nano_fails`：0.3 恰 PASS、0.3 + 1e-9 FAIL（闸门容差已收到 1e-12，见第 7.1 节）。

### 12.5 真实网关主链与 TLS 口径自证

http 模式下输出由网关决定，「差值恒 0」不再成立（见 `docs/determinism.md`），所以真实主链改用假 Transport：
只替换 socket 层，`HttpGateway.generate()` 的请求体构造、`_parse`、重试分类都照常执行，响应体是合法网关 JSON。

```bash
python scripts/verify_http_gateway.py --log evidence/http-gateway-pipeline.log
python scripts/check_tls_policy.py --log evidence/tls-policy.log
```

预期末行：

```
RESULT: PASS cases=3 stub_selfcheck=1 http_pipeline=1 gate_fail=1 diff_cards=5 samples=20 requests=80
RESULT: PASS file=ops/evals/gateway.py cert_none=0 unverified_context=0 verify_false=0 check_hostname_false=0 verify_attr=absent default_verify=required proxy_switch=present ca_bundle=present
```

对应单测：`tests/test_real_gateway_pipeline.py`（`test_http_gateway_pipeline_*` 与保留的 `test_stub_selfcheck_*`）、
`tests/test_gateway_transport_security.py`（默认 CA 校验、CA bundle、缺失/损坏 CA、代理开关、无跳过校验开关）。

### 12.6 主 CLI 非桩对比（真实 HTTP 入口，不依赖外部模型）

```bash
python scripts/verify_cli_http_compare.py --log evidence/r16-cli-http-compare.log
# RESULT: PASS cli_runs=3 http_requests=100 v1_vs_v1=zero-delta v2_vs_v1=delta>0 fail_demo=exit1
```

脚本内部展开的三条命令就是主入口本身（等价于手工跑，只是把 `--gateway-url` 换成本地回环地址）：

```bash
# 1) v1 vs v1 自检（http 链上差值仍必须 0.00）
python -m ops.evals run --function event_plan --template-version v1 --baseline v1 \
  --gateway http --gateway-url http://127.0.0.1:<port> --allow-private-network --seed 42 \
  --ratings-a evals/scorers/rater_a.csv --ratings-b evals/scorers/rater_b.csv --out <tmp>
# 2) v2 vs v1 对比（差值由 Prompt 里的模板文本决定）
python -m ops.evals run --function event_plan --template-version v2 --baseline v1 \
  --gateway http --gateway-url http://127.0.0.1:<port> --allow-private-network --seed 42 \
  --ratings-a evals/scorers/rater_a.csv --ratings-b evals/scorers/rater_b.csv --out <tmp>
# 3) 降分演示：v2 的 relevance 改成「同样例 v1 分 - 0.5」，期望 exit 1
```

实测差值：`actionability +0.61`、`completeness +0.62`、`relevance +0.58`（v2 高于 v1）；降分后
`relevance -0.50`、`GATE: FAIL exit=1`，理由含 `relevance` 与 `0.500`。脚本自己起假模型网关、
自己收 100 次请求，并对 `feature_code` / `X-Feature-Code` / `metadata.billing_feature` 与「版本只由 Prompt 判定」
逐项断言，所以这条证据不依赖任何外部服务。

## 13. 已知限制

- 桩是按规则模拟的模板差异，不是真实模型输出；真实环境用 `--gateway http` 指向网关即可，两者接口一致。
- `scripts/verify_cli_http_compare.py` 用的是**本地假模型**（只读 Prompt 的确定性替身），它证明的是「主 CLI 的
  http 链路会把模板差异如实带进指标与闸门」，不证明某个真实模型在 v2 上一定更好；真实模型差异需把
  `--gateway-url` 指到实际网关后重跑同一条命令。
- `HttpGateway` 不提供跳过 TLS 校验的开关：默认系统 CA，自签证书走 `ca_bundle`（只用该包、不叠加系统库），可再叠加 `pin_sha256` 叶证书指纹白名单；代理默认跟随环境变量，可用 `trust_env_proxy=False` 关闭（详见 `docs/gateway.md`）。
- 指纹钉扎钉的是**叶证书 DER 的 SHA-256**，不是 SPKI；证书续期（同一公钥、新证书）会改变指纹，需要同步更新白名单。钉扎列表在客户端构造时读取，运行中不热加载、不支持按主机名分桶。
- 本仓库没有对真实公网 CA 端点跑过在线联调（默认全离线，也不在 CI 联网）：TLS 三层口径由单元测试用假 socket / 假 Transport 与静态扫描证明，真实环境首次接入时建议先跑一次 `--gateway http` 的小样本并检查 `gateway_requests.jsonl`。
- 仓库里的评测集、模板、样例输出与评分备注全部是虚构数据：机构名统一写成「示例公司A/B」这类占位或不出现，
  不出现真实姓名与联系方式；`scripts/check_no_pii.py` 对全仓库做兜底扫描，命中即失败。
- 评分 CSV 是人工分，运行器只负责合并与统计，不做自动打分；两版 CSV 都按 `template_version` 过滤后各自合并，未标版本的行会同时进入两版，这是输入数据的选择，不是指标共享。
- `meeting_summary` 的引用默认只做 id 级校验；要证明「片段确实来自该来源」，输出需同时带 `citation_quotes`（每个 id 一个原文片段），运行器会做精确子串匹配。旧输出不带该字段时无法做片段级证明。
- 报告里的「代码版本」依赖运行目录处于 git 仓库内；获取不到时显示 `unknown`，不影响闸门结论。
- 仓库内示例运行的 `run.json` 记录的是**生成时点**的 commit：产物要先落盘再提交，提交哈希无法自引用，
  所以 `evals/runs/*/run.json` 里的 commit 会比最终 HEAD 旧一两个提交，以仓库最新提交与 `git log` 为准。
- `evidence/shots/*.png` 是用 Chromium 把已提交的 `report.html` 渲染出来的静态截图：同一浏览器版本下重渲染
  逐字节一致（`MANIFEST.txt` 钉了 sha256），换浏览器大版本后像素可能略有差异，以仓库内已提交的 PNG 与清单为准；
  重渲染要 playwright（`requirements-optional.txt`），运行期和 CI 都不依赖它。

## 14. 数据均为虚构

- 评测集（`evals/datasets/*.json`）、模板注册表（`evals/templates/registry.json`）、评分 CSV（`evals/ratings/`、
  `evals/scorers/`）与样例输出，全部由仓库内脚本生成或手写虚构，不来自任何真实业务系统。
- 不含真实客户、员工、机构与运营指标：机构名统一写成「示例公司A/B」这类占位或不出现，评分人只有 `rater_a` /
  `rater_b`，预算、转化率、延迟等数字都是编造的示例值。
- `evals/runs/*` 只是样例产物，用于演示报告版式与字段（6 个目录：2 个自检、4 个对比；来源与复现命令见 §1.3）；
  没有业务含义，不能当作真实评测结论引用。
- `evidence/shots/*.png` 是上述样例报告的截图，内容与 `evals/runs/*` 同源，同样全部虚构，不含真实客户信息。
- 兜底校验：`python scripts/check_no_pii.py` 对全仓库做 PII 扫描，并对 `*.html` 产物检查 `<script` 与
  `onerror=`，命中任何一条即退出 1；报告里的全部文本与属性值都由 `ops/evals/report.py` 统一转义，
  覆盖用例见 `tests/test_html_escaping.py`。
- 接入真实数据时不要直接改仓库内样例：另建私有数据集并在受控环境运行，本仓库只保留虚构样例。
