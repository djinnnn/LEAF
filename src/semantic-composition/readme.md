Global Semantic Composition
# 目标：恢复全局的状态
先恢复各主体的局部状态，再通过 message / event / shared variable / dependency 进行组合。

也就是更像：
\[
EFSM_{client}
\parallel
EFSM_{server}
\parallel
EFSM_{QUIC}
\parallel
EFSM_{DNS}
\]
然后再形成全局系统模型。
