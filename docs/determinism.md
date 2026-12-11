# 确定性口径：为什么自检差值为 0，以及什么时候不成立

本文对应题面编号 `S5-OPS-040`。评测运行器的报告、`results.jsonl` 与 `run.json` 要能被复核，
关键前提是「同一输入得到同一输出」。下面把这条前提拆成可验证的三层。

## 1. 桩输出的确定性来源

`--gateway stub`（默认）下，输出由下面这个摘要唯一决定（`ops/evals/gateway.py` 的 `_digest`）：

```
digest = sha256(seed | function | template_version | sample.id)
```

`StubGateway.generate()` 用该摘要构造输出（`ops/evals/gateway.py` 的 `_stub_output`），
并把 `latency`、`request_id` 也从摘要派生。因此：

- 同一 `seed` + 同一功能 + 同一模板版本 + 同一样例 id → **逐字节相同**的输出；
- 只要 `--seed` 不变，重跑同一份评测集得到的 `results.jsonl` 逐字节一致（唯一例外是实际运行耗时与
  `run.json` 里的时间戳 / commit 这类元数据）；
- 报告正文（`report.md` / `report.html`）在去掉 `run_id` 与时间戳后逐字节一致。

这条由 `scripts/verify_determinism.py` 钉住，末行固定为：

```
RESULT: PASS runs=2 identical=2 selfcheck_pass=1 downgrade_fail=1 cards=5 pii_pass=1 offline_pass=1 shots_pass=1
```

## 2. 「差值恒 0」成立的前提

v1 对 v1 自检时差值为 0，成立条件是：**基线与目标使用同一 seed，且跑的是同一样例集合**。
此时两次（实际上只跑一次版本、左右复用同一份结果）调用命中同一摘要，输出逐字节相同，
指标相同，闸门三条规则都通过。

如果换成「同版本但不同 seed」，桩会生成不同输出，差值就不再是 0；
如果换成不同版本（v1 vs v2），桩按版本模拟模板差异，差值本来就应当大于 0。

这两条不是口头声明：`tests/test_selfcheck_detects_regression.py` 用 10 条变异用例证明「零差值不是恒过」——
分别把闸门、指标聚合、评分合并（注入否决）、Schema 检查器和桩输出改坏，同一条自检命令必须变红；
另外两条有界性质断言「改 seed 输出必须变化」「v2 vs v1 必须出现非零差异分」。桩模式能保证的是
「同一输入 → 同一输出」这条链路可复现，真实回归的检出能力由变异用例证明。

## 3. 真实网关模式下的边界

`--gateway http` 时输出由网关决定，`seed` 只是请求体里的采样参数，不能保证两次请求逐字节相同。
因此：

- 「差值恒 0」在 http 模式下**不成立**，也不能拿它当主链正确性的证据；
- v1 对 v1 自检**固定走 stub**：`run.json` 里 `gateway_mode: "stub"`，报告里标注 `gateway=stub`；
- 真实网关主链用另一条证据链验证：`tests/test_real_gateway_pipeline.py` 用注入的假 Transport 让
  `HttpGateway.generate()` 真正执行（请求体、`_parse`、重试都在），响应体是合法网关 JSON，
  再断言同一套评分合并 / 闸门 / 差异逻辑成立；`scripts/verify_http_gateway.py` 把这条链跑成可 grep 的日志，
  末行固定为：

```
RESULT: PASS cases=3 stub_selfcheck=1 http_pipeline=1 gate_fail=1 diff_cards=5 samples=20 requests=80
```

## 4. 三步复现

```bash
python -m pip install -r requirements.txt
python -m ops.evals run --function event_plan --template-version v1 --baseline v1 --seed 42
python scripts/verify_determinism.py
```

预期末行：

1. 安装：`Successfully installed pytest-8.4.2`（已装过时是 `Requirement already satisfied: pytest==8.4.2`）；
2. 自检运行：先打印 `[ops.evals] GATE: PASS exit=0`，最后一行是本次运行的
   `[ops.evals] html: evals/runs/event_plan-v1-vs-v1-<UTC 时间>-s42/report.html`；
3. 确定性自证：`RESULT: PASS runs=2 identical=2 selfcheck_pass=1 downgrade_fail=1 cards=5 pii_pass=1 offline_pass=1 shots_pass=1`。

三次运行的退出码都应为 0。运行产物只写 `evals/runs/`，不写任何业务库表。

## 5. 输入读取的可复现性

评测集、模板注册表、评分 CSV、`run.json` 与 `gateway_requests.jsonl` 都经 `ops/evals/safeload.py`
统一载入：同一份字节两次解析得到同一份对象（重复键直接拒绝，不存在「静默取后者」的顺序歧义）；
白名单外的未知字段被丢弃且只累计计数，不参与渲染，因此也不会让两次运行的报告出现字节差异。
拒绝策略与退出码见 README 第 7.2 节。
