# Why did the primary route last 230 seconds?

The [local replay](replay.md#result-on-2026-12-12) reproduced the 230 s
timeout on home. Cloud switched at +173.631 s, yet all 2,299 ping
observations timed out. Home received another keepalive and its primary
BGP session remained Established. Neither side showed a stale primary
path in 230 samples per router. The replay alone cannot establish whether
graceful restart (GR) helper mode was necessary. The archived run lacks
the live GR state and exact drop rule.

| Question | Observation |
| --- | --- |
| Did home keep the primary for 230 s with one-way loss and helper enabled? | Yes, in the single ping-only replay. No home withdrawal or switch. |
| Which directions and helper modes reproduced that outcome under load? | Pending |
| After both routes switched, how long did GET, Report and a TCP echo take? | Pending |
| Did a TCP probe detect a forwarding black hole with stable BGP and BFD? | Pending |

## How to read the experiment

The [lab](README.md) uses two independent Docker bridges, kernel WireGuard,
two FRR routers and a client and server. The [environment](environment.md)
records the rebuilt daemons and host. The first replay uses FRR 8.4.4,
60/180 s BGP timers, default helper mode and only 100 ms pings during a
home-to-cloud drop. A home withdrawal without backup differs from keeping
the primary. Either can leave the client without replies.

The [matrix](matrix.md) crosses the two drop directions and bidirectional
loss with helper on and off. Only the six 230 s cells address the historical
deadline. The 30 s cells also cover a stopped or restarted routing daemon
and a forwarding-only drop. Each cell has five assignments. Both FRR
versions retained helper mode after `bgp graceful-restart disable` in the
[CLI check](environment.md#cli-and-matrix-functional-checks-2026-12-12-utc).
The disabled controls use `bgp graceful-restart-disable`.

Route monitors timestamp kernel changes on both routers. The first time
both use backup starts the post-switch clock. A fresh GET, a Report on
a shared gRPC channel and a new echo on the same TCP socket test different
recovery paths. gRPC can reconnect. The F4 alarm uses PathWatch's TCP
probe and CUSUM on connection failures with a fixed 5% reference, distinct
from the deployed five-minute latency detector.

## Limits

No cells were removed from the design. The old tunnels shared an underlay.
Here the paths share one host, with separate bridges and fresh sessions.
Helper pairs alternate within a window, but fault directions use separate
windows. BGP samples can miss short stale intervals. A CLI timeout can end
a capture. Route events in one read share a timestamp, so a primary
restoration time can be ambiguous when it coincides with a withdrawal.
