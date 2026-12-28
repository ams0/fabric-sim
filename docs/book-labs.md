# 1. Setting up the labs

Every lab is a running simulator plus a terminal. This chapter prepares both.

## Start a simulator

Install fabric-sim as described in [Getting started](getting-started.md), or use the
[container](docker.md). Each lab names the topology it starts from:

```sh
fabric-sim serve evpn-vxlan
```

With Docker, that is:

```sh
docker run --rm -p 8080:8080 ghcr.io/ams0/fabric-sim:latest serve evpn-vxlan
```

Some labs use a small topology printed in the chapter. Save it as `lab.yaml` and run
`fabric-sim serve lab.yaml`. With Docker, mount it:

```sh
docker run --rm -p 8080:8080 -v "$PWD/lab.yaml:/lab.yaml" ghcr.io/ams0/fabric-sim:latest serve /lab.yaml
```

Start every lab from a fresh simulator, or put a used one back with `reset_lab`, defined below.

You can also do the labs in the web UI at `http://localhost:8080/ui/`: load the topology from
*Examples*, use the *Reachability* page for traces, and open a device's terminal for the CLI steps.

## The helper script

The labs talk to the simulator over HTTP with `curl` and `jq`. To keep the commands short, save this as
`lab.sh`, then load it in your terminal with `. ./lab.sh`:

```bash
# lab.sh
S=${S:-http://127.0.0.1:8080}
J='content-type: application/json'
SONIC='admin:YourPaSsWoRd'
SRX='root:Juniper123'

# trace SOURCE DESTINATION [PROTOCOL] [PORT]: follow a packet, one decision per line
trace() {
  curl -s "$S/sim/reachability" -H "$J" \
    -d "{\"source\":\"$1\",\"destination\":\"$2\",\"protocol\":\"${3:-icmp}\",\"port\":${4:-null}}" |
    jq -r '(.forward[]? | "\(.device): \(.action)"),
           (if .reachable then "=> reachable" else "=> BLOCKED: \(.reason)" end)'
}

# verdict SOURCE DESTINATION [PROTOCOL] [PORT]: only the last line of a trace
verdict() { echo "$1 to $2 $(trace "$@" | tail -n 1)"; }

# matrix [PROTOCOL]: who can reach whom
matrix() {
  curl -s "$S/sim/reachability/matrix?protocol=${1:-icmp}" |
    jq -r '.matrix | to_entries[] | "\(.key) -> \([.value | to_entries[] | select(.value) | .key | split(":")[0]] | join(" "))"'
}

# db SWITCH 'JQ EXPRESSION': edit a switch's CONFIG_DB as one validated change
db() {
  curl -s -u "$SONIC" "$S/devices/$1/_sim/config_db" | jq "$2" |
    curl -s -u "$SONIC" -X PUT -H "$J" "$S/devices/$1/_sim/config_db" --data-binary @- |
    jq -r '"REFUSED: " + .["ietf-restconf:errors"].error[0]["error-message"]'
}

# srx FIREWALL: read set/delete commands from standard input and commit them
srx() {
  curl -s -u "$SRX" "$S/devices/$1/rpc/load-configuration@action=set@format=set" --data-binary @- >/dev/null
  curl -s -u "$SRX" -X POST "$S/devices/$1/rpc/commit-configuration" |
    jq -r 'first(.. | ."error-message"? // empty) // "commit complete"'
}

# routes SWITCH [VRF]: the routing table, with where each route came from
routes() {
  curl -s "$S/sim/devices/$1/routing" |
    jq -r --arg v "${2:-default}" '.rib[$v][]? | "\(.prefix)  \(.protocol)  \(.nexthops | join(", "))"'
}

# sessions: every BGP session in the fabric
sessions() {
  curl -s "$S/sim/routing" |
    jq -r '.sessions[] | "\(.device) \(.vrf) \(.neighbor) -> \(.peer // "?"): \(.state)\(if .reason then " (\(.reason))" else "" end)"'
}

# host NAME ADDRESS/LENGTH [GATEWAY]: configure a server's eth0
host() {
  curl -s -X PUT "$S/devices/$1/agent/v1/nics/eth0" -H "$J" \
    -d "{\"address\":\"$2\"${3:+,\"gateway\":\"$3\"}}" >/dev/null
}

# cable up|down DEVICE:PORT: replug or unplug the cable in that port
cable() {
  id=$(curl -s "$S/sim/topology" | jq -r --arg p "$2" '.links[] | select(.a == $p or .b == $p) | .id')
  curl -s -X POST "$S/sim/links/$id/$1" | jq -r '"\(.a) -- \(.b): \(if .up then "up" else "down" end)"'
}

# reset_lab: back to the configuration the topology started with
reset_lab() { curl -s -X POST "$S/sim/reset" >/dev/null; }
```

`db` deserves a word. CONFIG_DB is the database in which SONiC keeps its configuration, as tables of
keys with fields. `db` downloads it, applies your edit and uploads the result. The switch validates
the whole new configuration, and either accepts all of it or refuses all of it. A key such as
`Vlan100|Ethernet0` joins two names with a `|`.

Your own software wouldn't use `db`: it would use the switch's [RESTCONF or gNMI API](sonic.md). For a book,
the raw tables are the clearest way to show what is configured.

## Check that it works

With `evpn-vxlan` running and `lab.sh` loaded:

```bash
matrix
```

```output
gpu01:eth0 -> gpu02 gpu05 gpu06 internet
gpu02:eth0 -> gpu01 gpu05 gpu06 internet
gpu03:eth0 -> gpu04 gpu07 gpu08 internet
gpu04:eth0 -> gpu03 gpu07 gpu08 internet
gpu05:eth0 -> gpu01 gpu02 gpu06 internet
gpu06:eth0 -> gpu01 gpu02 gpu05 internet
gpu07:eth0 -> gpu03 gpu04 gpu08 internet
gpu08:eth0 -> gpu03 gpu04 gpu07 internet
internet:eth0 ->
```

Each line lists what one endpoint can reach. gpu01, gpu02, gpu05 and gpu06 belong to tenant A, the others
to tenant B, and no tenant reaches the other. Everyone reaches `internet`, and `internet` reaches no one.

Now change something and see it refused:

```bash
db leaf1 '.VLAN_MEMBER["Vlan100|Ethernet999"] = {tagging_mode: "untagged"}'
```

```output
REFUSED: VLAN_MEMBER Vlan100|Ethernet999: interface Ethernet999 does not exist
```

Nothing was changed, because validation covers the whole configuration. Silence from `db` means the change was
accepted.

## Commands on a device

Blocks that start with a device prompt are typed on that device's CLI:

```console
admin@leaf1:~$ show vlan brief
VLAN ID  IP Address  Ports        Port Tagging
-------  ----------  -----------  ------------
100                  Ethernet0    untagged
                     Ethernet4    untagged
                     Ethernet112  tagged
200                  Ethernet8    untagged
                     Ethernet12   untagged
999                  Ethernet112  tagged
```

Open it in the UI's terminal, or over SSH: `ssh -p 2201 admin@localhost`. The ports and passwords are in the
topology file and on the UI's Devices page. With Docker, publish the SSH ports too (`-p 2200-2399:2200-2399`).

## What to remember

- Each lab starts from the topology in its first command, freshly loaded.
- `trace` explains one packet; `matrix` shows the whole fabric.
- `db` and `srx` change configuration, and the devices validate it like real ones.
