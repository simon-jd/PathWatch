#!/bin/sh
# A router never switches namespaces. Drop the unconditional request for
# CAP_SYS_ADMIN from the daemons' lists, keeping FRR's normal privilege drop.
set -eu
set -- zebra/main.c bgpd/bgp_main.c bfdd/bfdd.c
targets="zebra/zebra bgpd/bgpd bfdd/bfdd"
if test -f mgmtd/mgmt_main.c; then
    set -- "$@" mgmtd/mgmt_main.c
    targets="$targets mgmtd/mgmtd"
fi
for src do
    grep -q ', ZCAP_SYS_ADMIN' "$src"
    sed -i 's/, ZCAP_SYS_ADMIN//g' "$src"
done
make -j6 $targets
mkdir /out
for target in $targets; do
    install -s "$(dirname "$target")/.libs/$(basename "$target")" /out/
done
