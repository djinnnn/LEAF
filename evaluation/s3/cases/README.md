# S3 安全案例配置与证据清单

建立日期：2026-10-20。

本目录完成安全驱动设计的第一步：选择案例、固定来源版本、明确性质与观测、盘点外部依赖和未解决项。三个配置用于后续语义契约与转移设计，**不是** `run_s3_s4.py --contract-profile` 接受的可执行契约。它们统一标记 `transition_ready: false` 和 `runtime_validated: false`。

总设计见 [面向安全验证的 S3 语义组合设计](../../../archive/20261022-s3-organization/history/security-driven-s3-design.md)。本目录中的版本选择和新查证结果更新了总设计中“尚未选定客户端”“尚未定位 BIND 补丁”的阶段状态。

## 文件与读取顺序

| 文件 | 内容 |
|---|---|
| [evidence.json](evidence.json) | 统一来源编号、固定修订、文件 SHA-256、核对位置和证据边界 |
| [doq-coredns.json](doq-coredns.json) | CoreDNS DoQ 的流、任务和 worker 生命周期案例 |
| [doh-bind.json](doh-bind.json) | BIND DoH 的输入处理、背压与连接清理案例 |
| [doh-firefox.json](doh-firefox.json) | Firefox TRR-first 与 TRR-only 的回退策略对照 |

建议先读以下案例说明，再按配置中的 `evidence_refs` 查询证据。`properties` 是待落实的性质定义，`expectation`、`hypothesis` 和 `planned_controls` 是待检查预期，不是已验证结果。参数中的 `null` 表示尚未选定，不能当作零、无限或默认值。

## 案例总览

| 案例 | 固定对象 | 要回答的问题 | 已取得的依据 | 主要下一步 |
|---|---|---|---|---|
| DoQ 资源耗尽 | CoreDNS 1.14.2／1.14.3；1.12.1／1.12.2 作历史对照 | worker 上限为何不足以约束等待任务，版本差异如何影响资源生命周期？ | 两份公告、四个版本源码及各自 quic-go 依赖 | 建立接纳、部分读取、等待和释放契约 |
| DoH 资源耗尽 | BIND 9.18.32／9.18.33 和对应修复提交 | 输入工作量、输出积压与连接清理如何共同影响正常服务？ | ISC 公告、发行变更记录、补丁及版本源码 | 将四类修复机制拆成可检查接口和转移 |
| DoH 降级 | Firefox 128.0 的显式 TRR-first／TRR-only 配置 | 干扰后是否进入 native 路径，何时真正发送明文查询？ | 固定发行版的 resolver、偏好及 TRR 代码 | 连接失败、重试、native 与发包观测的语义链 |

这些都是固定版本的研究案例，不是当前部署版本推荐。DoH 降级案例没有指定 CVE；它研究公开策略允许的回退及其安全边界，不能仅凭回退出现就宣称发现实现漏洞。

## DoQ 案例

### 版本与策略

主对照选择 `v1.14.2 → v1.14.3`，因为两者声明的 quic-go 均为 `v0.59.0`，便于缩小依赖变化的干扰。历史对照 `v1.12.1 → v1.12.2` 同时改变了 quic-go 版本，不能仅凭运行差异把结果全归因于 worker 池。

| 版本 | 接纳与任务策略 | quic-go |
|---|---|---|
| 1.12.1 | 接纳流后直接创建处理任务 | 0.50.1 |
| 1.12.2 | 连接循环等待 worker 后创建处理任务 | 0.52.0 |
| 1.14.2 | worker 池满时创建额外等待任务 | 0.59.0 |
| 1.14.3 | 连接循环内等待 worker，并支持连接取消 | 0.59.0 |

证据编号为 `core-v版本-server` 和 `core-v版本-deps`。固定修订及下载校验值保存在证据清单；可从 [CoreDNS 1.14.2 源码](https://raw.githubusercontent.com/coredns/coredns/dd1df4f5db93767a44e37638df44969503b320d2/core/dnsserver/server_quic.go)和 [1.14.3 源码](https://raw.githubusercontent.com/coredns/coredns/17fceec6d93fd1dde5ba6888c363f131ff6d647f/core/dnsserver/server_quic.go)复核主对照。

需要修正一个容易过度概括的说法：1.12.1 的 `MaxIncomingStreams` 实际设为 `math.MaxUint16`，因此不能写成“没有任何流数限制”；问题在于较大的每连接流额度和缺少相应 worker 接纳门槛，不能据此推出服务器资源受到充分约束。[1.12.1 源码](https://raw.githubusercontent.com/coredns/coredns/707c7c10acd52cb94e959e76ae233d9b76af0854/core/dnsserver/server_quic.go)

公告分别对应 [CVE-2025-47950](https://github.com/coredns/coredns/security/advisories/GHSA-cvx7-x8pj-x2gw) 和 [CVE-2026-32934](https://github.com/coredns/coredns/security/advisories/GHSA-2wpx-qpw2-g5h5)。版本对照不确定 2026 问题最早引入的提交，也不将修复版本解释成全局资源安全证明。

### 性质与观测

配置定义四个性质：worker 容量不变量、等待任务增长的可达性与参数对照、条件性的资源释放，以及合法服务损失。

必须同时观察 worker 占用、独立等待任务、底层流和缓冲，以及合法请求完成。连接循环阻塞后，QUIC 内部仍可能持有流或数据；不能把未被应用接纳的工作视为零成本。

第一版保留部分消息接收状态。读取未完成、连接仍活跃和任务仍持有槽位必须能够同时表达。超时、取消、读取返回和最终释放需要分步契约，不能将关闭视为瞬时清空一切。

尚未确定的主要部分是 quic-go 的排队与信用语义、错误传播、超时、真实资源成本和正常负载。预算有限的模型用于观察增长和服务损失，不自动证明任意规模的无界性。

## BIND DoH 案例

### 已定位的补丁

选择 9.18 分支，固定发布版 `v9.18.32` 与 `v9.18.33`。修复提交是：

```text
e733e624147155d6cbee7f0f150c79c7ac6b54bb
```

官方发行变更记录明确将该提交关联到 CVE-2024-12705。[BIND 9.18.33 变更记录](https://bind9.readthedocs.io/en/v9.18.33/changelog.html#bind-9-18-33)

本次通过 ISC 官方 GitHub 镜像核对了提交及相关 diff；GitLab 页面未能读取。该提交有两个父提交，配置记录了拟用来隔离补丁的第一父提交，避免将合并提交误当作普通单父提交。[修复提交](https://github.com/isc-projects/bind9/commit/e733e624147155d6cbee7f0f150c79c7ac6b54bb)

### 四个子机制

| 子案例 | 关注点 | 源码定位 |
|---|---|---|
| `B-input` | 输入批次与异步继续，避免一次处理占用过多工作量 | `http_readcb`、`http_process_input_data`、`http_do_bio_async` |
| `B-backpressure` | 发送进度和活跃请求限制继续消费输入 | `http_process_input_data`、`http_writecb`、`http_too_many_active_streams` |
| `B-overhead` | 输入处理量与实际 DNS 进展之间的差异 | `http_is_flooding_peer` |
| `B-cleanup` | 计时、读暂停及关闭后的回收 | `http_do_bio`、`finish_http_session` 及 TCP/TLS 计时改动 |

这些定位来自固定版本和修复 diff，不是从 CVE 标题推测。模型应区分应用已完成查询、响应已提交、传输发送完成和对端应用读取；它们不能自动合并成一个“响应完成”。同样，抽象对象的 `closing` 不直接等同于操作系统的 `CLOSE_WAIT`。

性质包括背压约束、单次处理工作量、条件性连接回收和正常接入／查询服务。HTTP/2 的无效输入也可能在 DNS 请求形成之前消耗资源，不能只从有效请求进入 S3 模型。

下一步需要固定 nghttp2、libuv、TLS 库及系统环境，落实计时器与回调顺序，并确定哪些输入类别足以表达这些机制。完整发布版还包含其他修复；性能对照需要区分安全补丁与后续优化，不能用整个版本性能差替代因果分析。

## Firefox DoH 回退案例

### 客户端与策略选择

选用历史发行版 Firefox 128.0：

```text
FIREFOX_128_0_RELEASE
14b32d530926c66251f10fe2410184f7cc7de839
```

第一版直接固定偏好和每请求有效模式，不通过当前 UI 的“默认保护”或“最高保护”标签推定历史版本行为。Mozilla 文档用于策略背景；具体重试和例外分支以固定源码为准。[TRR 实现文档](https://firefox-source-docs.mozilla.org/networking/dns/dns-over-https-trr.html)

| 变体 | 明确设置 | 检查目标 |
|---|---|---|
| `F-first` | `network.trr.mode = 2`，恢复性错误允许重试，`strict_native_fallback = false` | 指定失败条件下是否从 DoH 进入 native |
| `F-only` | `network.trr.mode = 3`，其他相关设置保持一致 | 有效模式仍为 TRR-only 时，是否避免 native 重试 |

源码中的 `ComputeEffectiveTRRMode` 可能因排除域等原因改变请求模式；`MaybeRetryTRRLookup` 根据有效模式、失败原因和尝试次数决策。因此，不能仅以全局 `mode=3` 定义所有请求都不得使用 native 的性质。[固定版本 nsHostResolver.cpp](https://hg.mozilla.org/releases/mozilla-release/raw-file/14b32d530926c66251f10fe2410184f7cc7de839/netwerk/dns/nsHostResolver.cpp)

### 最小隔离场景

主场景采用未命中缓存、非排除的普通 A 查询，无用户例外或每请求禁用 TRR 标志。测试提供者地址预先固定，避免把提供者 bootstrap 与被测查询混淆。明确覆盖 `confirmationNS=skip` 和 `temp_blocklist=false`，暂时隔离确认状态及跨查询 blocklist 传播；这些是实验选择，不是声称浏览器默认如此。

攻击者只干扰 DoH 路径交付，不修改配置、不伪造通过认证的响应。正常网络和 native 路径仍可用。首先分析超时或发送失败，其他失败类别单独扩展。

### 降级与明文观测

保留两个不同事件：

1. 被测查询进入 `NativeLookup`。
2. 被测查询实际通过 Do53 发送。

第一项不必然推出第二项：操作系统可能命中缓存或使用加密解析。主场景显式采用 native=Do53 的环境契约，真实复跑时仍需核对实际路径。

`F-first` 中出现回退，可以说明机会式保护在干扰下的边界，但不自动构成该策略违约或新 CVE。`F-only` 的性质限定于有效模式保持、无授权例外的查询。两者都同时记录可用性，避免把“没有泄露但解析失败”记成降级。

后续扩展再引入 confirmation、动态 blocklist、排除路径及用户授权。它们不能被当前最小场景的结论覆盖。

## 证据组织与复核

证据清单包含 23 项来源。固定源码使用完整修订 URL，并对实际下载的原始字节计算 SHA-256；补丁条目的校验值对应 GitHub API 响应，不是 git 对象哈希或原始 patch 的校验值。公告和网页没有保存内容快照，单独标记了这一边界。

源码临时副本位于 `/tmp`，不作为持久依赖。后续可按目录中的固定 URL 重新下载并核对哈希；仓库不复制第三方源码全文。网页的访问日与源码修订分别记录，来源编号在配置之间共享。

每个配置具有同一组主要字段：

| 字段 | 含义 |
|---|---|
| `scope`、`versions` | 性质适用范围及固定版本 |
| `threat_model` | 攻击者能力、初态和环境 |
| `properties`、`observations` | 待检查性质及其所需观测 |
| `parameters` | 待确定数值、含义及何时必须确定 |
| `external_dependencies` | 底层库、系统与运行时契约 |
| `unresolved` | 明确问题以及阻断哪类结论或后续阶段 |
| `evidence_refs` | 指向统一证据清单 |

当前是可解析、可追溯的案例登记结构，尚未注册为 S3 执行器的输入 schema。新增的字段和性质文字需要在下一阶段转成类型化契约、观测谓词和约束。

## 第一步的完成标准与下一步

本阶段已经完成三个案例的选择、源码版本固定、BIND 补丁定位、性质和观测定义、外部依赖及未解决项登记。尚未实施漏洞复现、构建测试、成本测量或 Maude 验证。

下一阶段优先处理：

1. 将 DoQ 接纳、等待、部分读取与释放落实为契约，建立第一个资源生命周期配置。
2. 将 BIND 的四个子机制转成独立但可组合的接口，避免直接套用 DoQ 的任务模型。
3. 为 Firefox 建立有效模式、失败、重试、native 和实际发送的事件关联。
4. 补齐各案例所需 S2 条款，并保持规范事实、实现选择和实验假设的来源区分。

这些缺口阻止的是转移生成或更强结论，不影响本次案例与证据清单作为下一阶段输入。
