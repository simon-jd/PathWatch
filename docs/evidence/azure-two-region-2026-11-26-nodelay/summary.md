| RPS | mode | rounds | p50 ms | p99 ms | p99.9 ms | CPU us/req | achieved rps | fail+err+timeout | status |
|---:|---|---:|---:|---:|---:|---:|---:|---:|---|
| 1000 | nodelay | 5/5 | 145.024 | 151.168 | 151.424 | 58.95 | 996.6 | 0 | complete |
| 1000 | nagle | 5/5 | 245.248 | 251.264 | 252.032 | 57.74 | 995.8 | 0 | complete |
| 5000 | nodelay | 5/5 | 145.920 | 151.168 | 151.808 | 51.65 | 4981.0 | 0 | complete |
| 5000 | nagle | 5/5 | 165.760 | 189.568 | 198.528 | 51.77 | 4980.4 | 0 | complete |

Lab A/B on two Azure VMs (h2load on site a, proxy and echo backend on site b), not a production measurement: n = 5 rounds x 120 s per (rate, mode) group, 20 cells. Median over rounds of each quantile (histogram lower bound); CPU us/req and achieved rps (completed requests / h2load-reported elapsed time) are medians of the per-round values. Latency includes the cross-region RTT. A group gets values only if every planned round is 'measured' (summary.json statuses, re-derived from the raw files by this analysis).

Analysis: git 12d849221ea5d061e41a14a4b2de9901105e9a19, bench/analyze.py sha256 5e09c0ac20575fdecefab06ee6eaf98b80ecfbdf87757d4a1eca74bc268723d0; run: git fe7b9137fc67af9412d5156c9d733253558788a7, 19 cells measured at run time (manifest.json).

Status re-derived from the raw files differs from the run-time status in result.json (result.json and manifest.json keep the run-time values):
- h2-r4-5000-nagle: run duration_invalid, analysis measured

Network security groups: besides SSH from the operator's /32, each site accepts inbound traffic only from the peer site's two public IPs (UDP 51820/51821, ICMP; TCP 18443 on site b from site a's path-1 address); everything else is denied.
