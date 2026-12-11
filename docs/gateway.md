# 网关口径：真实 HTTP、TLS、代理与凭据

本文对应题面编号 `S5-OPS-040`，说明 `ops/evals/gateway.py` 的传输层安全约束。

## 1. 两种实现，同一接口

`generate(call) -> GatewayResponse` 由 `--gateway stub|http` 切换，**默认 stub**；真实客户端必须显式传
`--gateway http`。早期版本读 `OPS_EVAL_GATEWAY_MODE` 环境变量，现已移除（环境变量能静默把离线运行变成联网，
属于不应保留的隐式开关），由 `tests/test_gateway_hardening.py` 钉住「设置该变量也仍是 stub」。

- `StubGateway`：不联网，按 `sha256(seed | function | version | sample.id)` 生成确定性输出，用于离线回归与自检；
- `HttpGateway`：POST `{base_url}/v1/generate`，标准库 `urllib` 实现，带超时、指数退避重试与错误分类。

两条路径共用 `build_request_payload()`，请求体里的 `feature_code` 固定为 `ops.eval`，
并在 `metadata.billing_feature`、`tags[0]` 与请求头 `X-Feature-Code` 上重复标注，调用方不得覆盖。

## 2. TLS：三层信任锚（系统 CA / 固定可信包 / 指纹钉扎），全部不可关闭

`UrllibTransport` 的 TLS 口径分三层，逐层收紧、可叠加；任何一层都没有「跳过校验」的开关：

1. **默认：系统 CA**——不传开关时用 `ssl.create_default_context()`，按系统 CA 校验证书链与主机名
   （`verify_mode = CERT_REQUIRED`、`check_hostname = True`）。
2. **固定可信包**——`ca_bundle=<PEM 路径>`（CLI `--ca-bundle`，env `OPS_EVAL_CA_BUNDLE`）用
   `ssl.create_default_context(cafile=...)` 建立 context；该 context 之后**不再** `load_default_certs()`，
   也就是**只信这一份 PEM、不叠加系统 CA**。文件不存在或不是合法 PEM → `GatewayError(kind="config")`，退出码 2，
   不会静默降级成「不校验」。
3. **指纹钉扎**——`pin_sha256=["<hex>", …]`（CLI `--pin-sha256`，env `OPS_EVAL_PIN_SHA256`，逗号分隔）：
   `PinnedHTTPSConnection.connect()` 完成握手后取**叶证书 DER**（`getpeercert(binary_form=True)`）算 SHA-256，
   与允许列表逐一比对（小写 hex，允许 `sha256:` 前缀，长度必须 64）；不匹配立即
   `GatewayError(kind="tls")` 并关闭连接。`PinnedHTTPSHandler` 负责把带钉扎的连接类装进 opener。
   钉扎是叠加在 1/2 之上的第二道锁，**不替代** CA 校验——系统 CA 或固定可信包照常生效。

两个开关只在 `--gateway http` 下有意义；`--gateway stub`（默认）传了任一个都会 `ConfigError`、退出码 2，
而不是静默忽略（否则「以为钉扎了，其实根本没联网」）。

代码里**没有** `verify` 参数，也没有关闭证书校验 / 主机名校验的常量或辅助函数：要信任一张新证书，
只能把它放进 CA bundle 或钉进指纹白名单，而不是关掉校验。

`HttpGateway(..., ca_bundle=..., pin_sha256=..., trust_env_proxy=...)` 会把这三个参数透传给默认的
`UrllibTransport`；注入自定义 `transport` 时以注入对象为准。

## 3. 代理：默认跟随环境变量，可显式关闭

- 默认 `trust_env_proxy=True`：`urllib.request.ProxyHandler()` 读取 `http_proxy` / `https_proxy` / `no_proxy`
  等环境变量；生产机上如果存在环境代理，请求会按环境配置走；
- `trust_env_proxy=False`：使用 `ProxyHandler({})`，请求不经过任何环境代理，避免环境代理把网关流量
  引到意外出口（例如排查「请求到底从哪台机器发出」时）。

代理开关只影响出口，不影响 TLS 校验：两种情况都仍然校验证书链与主机名。

## 4. 凭据只进请求头

`credential`（来自 `--gateway-key` 或 `OPS_EVAL_GATEWAY_KEY`）只写入 `Authorization` 请求头，
请求体里没有凭据字段；`gateway_requests.jsonl` 只记录请求体与响应元信息，不落密钥。
这条由 `tests/test_gateway.py` 与 `tests/test_real_gateway_pipeline.py` 双重断言。

## 5. 重试与错误分类

- 超时、连接失败、429、408、425、5xx 可重试，指数退避，`Retry-After` 优先；
- 400 一类客户端错误不重试；
- 响应必须是合法 JSON 且含 `output` 对象，否则抛 `GatewayError(kind="invalid_response")`；
  `usage` 缺失时按 0 计。

响应解析不裸用 `json.loads`：`ops/evals/gateway.py:225` 走
`safe_json_loads(text, schema=GATEWAY_RESPONSE_SCHEMA)`（字节上限、深度/键数上限、拒重复键、
拒 `__class__` / `__proto__` 一类键），`output` 若是 JSON 字符串再在 `:233` 套一层安全解析。
`InputError` 一律翻译成 `invalid_response` 且**不重试**（格式错误重试也不会变好）。
协议细节见 README 第 7.2 节。

## 5.1 地址策略与体积/时间上限

`HttpGateway` 构造时先过 `validate_gateway_url(url, allow_private_network=False)`，运行中再过上限：

- **协议白名单**：只接受 `http` / `https`；`file://`、`ftp://`、`data:` 等一律
  `GatewayError(kind="config")`（退出码 2），避免把本地文件或其它协议处理器当网关；
- **URL 不许内嵌凭据**：`https://user:secret@host` 直接拒绝，凭据只从 `OPS_EVAL_GATEWAY_KEY` 进请求头；
- **本机/私网默认拒绝**：回环主机名及其子域、回环地址、RFC1918 私有网段、链路本地地址与 IPv6 ULA
  这类字面量地址默认拒绝；本地联调必须显式
  `--allow-private-network`（或构造参数 `allow_private_network=True`）。这里只做字面量判断，
  **不做 DNS 解析**（解析本身就是一次网络 I/O，也会给 DNS rebinding 留口子）；
- **响应体上限**：2 MiB（`MAX_RESPONSE_BYTES`）。声明 `Content-Length` 超限直接拒；实际读取只多读 1 字节，
  超限即 `GatewayError(kind="invalid_response")` 且**不重试**；
- **超时上限**：0.1–60 秒且必须是有限数，越界在构造时拒绝（退出码 2），不会带着异常值进网络层；
- **TLS 不可关**：默认 `CERT_REQUIRED` + 主机名校验；固定可信包只能显式传 `ca_bundle`（不叠加系统 CA），
  可再叠加 `pin_sha256` 叶证书指纹白名单；没有 `verify` 开关。

反例用例：`tests/test_gateway_hardening.py`（22 条）；默认零外连的静态 + 构造自证：

```bash
python scripts/check_no_network_default.py
```

末行 `RESULT: PASS checks=11 network_calls=0`。

## 6. 自证命令

```bash
python scripts/check_tls_policy.py --log evidence/tls-policy.log
python scripts/verify_http_gateway.py --log evidence/http-gateway-pipeline.log
```

末行分别为：

```
RESULT: PASS file=ops/evals/gateway.py cert_none=0 unverified_context=0 verify_false=0 check_hostname_false=0 verify_attr=absent default_verify=required proxy_switch=present ca_bundle=present pin_sha256=present pin_enforced=tls ca_bundle_missing=rejected
RESULT: PASS cases=3 stub_selfcheck=1 http_pipeline=1 gate_fail=1 diff_cards=5 samples=20 requests=80
```