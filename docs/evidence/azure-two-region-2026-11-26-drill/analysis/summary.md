Lab drill on two Azure VMs, not a production measurement. site a: Standard_D2pls_v5 in westus; site b: Standard_D2als_v7 in francecentral.
Sample size per BFD profile/cut mode: pw-100x3/iptables: 12 cuts, pw-300x3/iptables: 12 cuts. All events are timed on one clock (site a).
Both WireGuard paths run between the same two VMs: they share the VM, NIC, host and Azure backbone and differ only in public IP, private IP and UDP port (separate 5-tuples), so they are not physically diverse paths.
Network security groups: besides SSH from the operator's /32, each site accepts inbound traffic only from the peer site's two public IPs (UDP 51820/51821, ICMP; TCP 18443 on site b from site a's path-1 address); everything else is denied. The tunnels need these rules.

### pw-100x3/iptables: 12 cuts (0 without recovery before restore)

| metric (ms) | n | p50 | p95 | max | min |
|---|---:|---:|---:|---:|---:|
| bfd_detect_ms | 12 | 261.004 | 295.975 | 295.975 | 212.549 |
| bfd_poll_ms | 12 | 298.601 | 374.65 | 374.65 | 230.532 |
| bgp_down_ms | 12 | 261.26 | 296.229 | 296.229 | 212.77 |
| route_switch_ms | 12 | 332.078 | 366.592 | 366.592 | 283.239 |
| bgp_after_bfd_ms | 12 | 70.69 | 71.253 | 71.253 | 70.536 |
| outage_gap_ms | 12 | 497.453 | 518.253 | 518.253 | 468.041 |
| outage_loss_ms | 12 | 480.0 | 500.0 | 500.0 | 450.0 |

Missing values (cuts without the event): none.

Run pw-100x3-iptables, BFD profile check (pw-100x3): bfd-peers-a-before.json: matches; bfd-peers-b-before.json: matches; bfd-peers-a.json: matches; bfd-peers-b.json: matches.

| i | apply_ms | bfd_detect_ms | bfd_stamp | bfd_poll_ms | bgp_down_ms | route_switch_ms | route_source | bgp_after_bfd_ms | lost | outage_gap_ms | outage_loss_ms | recovered | steady_primary_s |
|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 0 | 1.653 | 268.855 | source | 298.601 | 269.129 | 339.506 | monitor | 70.651 | 49 | 501.712 | 490.000 | True | 10.365 |
| 1 | 2.017 | 289.619 | source | 374.650 | 289.772 | 360.367 | monitor | 70.748 | 50 | 517.524 | 500.000 | True | 12.396 |
| 2 | 2.515 | 244.008 | source | 325.957 | 244.210 | 314.870 | monitor | 70.862 | 45 | 468.041 | 450.000 | True | 10.332 |
| 3 | 1.765 | 265.588 | source | 345.375 | 265.808 | 336.713 | monitor | 71.125 | 49 | 507.286 | 490.000 | True | 10.444 |
| 4 | 1.551 | 271.883 | source | 291.829 | 272.782 | 343.136 | monitor | 71.253 | 48 | 497.453 | 480.000 | True | 10.068 |
| 5 | 1.501 | 222.228 | source | 292.310 | 222.398 | 293.125 | monitor | 70.897 | 47 | 488.102 | 470.000 | True | 10.293 |
| 6 | 1.573 | 255.596 | source | 277.201 | 255.875 | 326.208 | monitor | 70.612 | 48 | 497.044 | 480.000 | True | 10.444 |
| 7 | 1.588 | 225.086 | source | 230.532 | 225.296 | 295.726 | monitor | 70.640 | 47 | 489.091 | 470.000 | True | 10.445 |
| 8 | 1.719 | 295.975 | source | 347.545 | 296.229 | 366.592 | monitor | 70.617 | 50 | 518.253 | 500.000 | True | 10.404 |
| 9 | 2.189 | 261.004 | source | 335.616 | 261.260 | 332.078 | monitor | 71.074 | 47 | 487.776 | 470.000 | True | 10.269 |
| 10 | 1.877 | 289.788 | source | 346.804 | 289.997 | 360.324 | monitor | 70.536 | 50 | 517.956 | 500.000 | True | 10.509 |
| 11 | 3.389 | 212.549 | source | 259.235 | 212.770 | 283.239 | monitor | 70.690 | 50 | 517.733 | 500.000 | True | 10.430 |

### pw-300x3/iptables: 12 cuts (0 without recovery before restore)

| metric (ms) | n | p50 | p95 | max | min |
|---|---:|---:|---:|---:|---:|
| bfd_detect_ms | 12 | 756.013 | 892.178 | 892.178 | 624.605 |
| bfd_poll_ms | 12 | 789.907 | 970.359 | 970.359 | 660.909 |
| bgp_down_ms | 12 | 756.2 | 892.359 | 892.359 | 624.868 |
| route_switch_ms | 12 | 826.914 | 962.837 | 962.837 | 695.212 |
| bgp_after_bfd_ms | 12 | 70.7 | 71.248 | 71.248 | 70.584 |
| outage_gap_ms | 12 | 998.076 | 1128.242 | 1128.242 | 906.92 |
| outage_loss_ms | 12 | 980.0 | 1110.0 | 1110.0 | 890.0 |

Missing values (cuts without the event): none.

Run pw-300x3-iptables, BFD profile check (pw-300x3): bfd-peers-a-before.json: matches; bfd-peers-b-before.json: matches; bfd-peers-a.json: matches; bfd-peers-b.json: matches.

| i | apply_ms | bfd_detect_ms | bfd_stamp | bfd_poll_ms | bgp_down_ms | route_switch_ms | route_source | bgp_after_bfd_ms | lost | outage_gap_ms | outage_loss_ms | recovered | steady_primary_s |
|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 0 | 3.024 | 756.013 | source | 787.169 | 756.200 | 826.914 | monitor | 70.901 | 96 | 977.168 | 960.000 | True | 10.293 |
| 1 | 1.689 | 788.116 | source | 838.401 | 788.310 | 858.816 | monitor | 70.700 | 103 | 1047.952 | 1030.000 | True | 10.322 |
| 2 | 1.733 | 767.482 | source | 780.814 | 767.713 | 838.730 | monitor | 71.248 | 98 | 998.076 | 980.000 | True | 10.125 |
| 3 | 1.695 | 734.147 | source | 816.395 | 734.349 | 804.832 | monitor | 70.685 | 95 | 967.392 | 950.000 | True | 10.427 |
| 4 | 1.721 | 875.164 | source | 893.655 | 875.412 | 945.779 | monitor | 70.615 | 108 | 1097.287 | 1080.000 | True | 10.410 |
| 5 | 1.593 | 624.605 | source | 660.909 | 624.868 | 695.212 | monitor | 70.607 | 108 | 1098.445 | 1080.000 | True | 10.213 |
| 6 | 2.089 | 689.391 | source | 771.886 | 689.558 | 760.289 | monitor | 70.898 | 90 | 918.112 | 900.000 | True | 10.150 |
| 7 | 1.778 | 736.688 | source | 789.907 | 736.995 | 807.389 | monitor | 70.701 | 95 | 968.222 | 950.000 | True | 10.378 |
| 8 | 1.718 | 892.178 | source | 970.359 | 892.359 | 962.837 | monitor | 70.659 | 111 | 1128.242 | 1110.000 | True | 10.379 |
| 9 | 1.633 | 633.047 | source | 662.145 | 633.289 | 703.940 | monitor | 70.893 | 89 | 906.920 | 890.000 | True | 10.320 |
| 10 | 1.941 | 878.187 | source | 938.762 | 878.428 | 948.771 | monitor | 70.584 | 109 | 1108.319 | 1090.000 | True | 10.060 |
| 11 | 1.530 | 847.492 | source | 912.030 | 847.716 | 918.224 | monitor | 70.732 | 106 | 1078.127 | 1060.000 | True | 10.265 |

Nearest-rank percentiles; with n < 20 the p95 is the maximum.
Milliseconds after t0 (the cut is in place): bfd_detect_ms, bfd_poll_ms, bgp_down_ms, route_switch_ms. bgp_after_bfd_ms is route_switch_ms - bfd_detect_ms; outage_gap_ms (receive gap around the longest run of lost probes) and outage_loss_ms (lost probes x probe interval) are durations, not times after t0. apply_ms: cut command start to return; steady_primary_s: seconds on the primary route when the pre-cut gate passed (- in runs recorded before that was logged).
