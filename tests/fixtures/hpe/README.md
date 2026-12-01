# HPE / Aruba parse fixtures

Device output for the ArubaOS-CX, ArubaOS-Switch (ProCurve) and Comware support.

- `*_live.txt`: real captures from lab gear (Comware 5, Comware 7 / HP 5900AF, ArubaOS-Switch 3810M, ArubaOS-CX 6300), each one an output that the ntc template mis-parsed. They were taken over from the pathfinderssh regression tests. The ProCurve excerpt has the "LLDP Remote Device Information Detail" header added back; real output always carries it.
- Everything else is test data from [ntc-templates](https://github.com/networktocode/ntc-templates) (Apache-2.0, Network to Code), copied from `tests/<platform>/<command>/*.raw`.

## LLDP template fixes in tfsm_templates.db

These three templates are marked `source='custom'` in the database. Each change fixes one of the live captures above.

- `hp_comware_display_lldp_neighbor-information_verbose`: the ntc version recorded a neighbor only on a "Maximum frame size" line. Comware 5 prints "Maximum frame Size", and many neighbors never send the line, so every neighbor but the last was lost. It now records at each neighbor index line (Comware 5 "Neighbor index", Comware 7 "LLDP neighbor index") and fills the local port down. PVID also matches Comware 5's "Port VLAN ID(PVID): 900". NEIGHBOR_DESCRIPTION is added.
- `hp_procurve_show_lldp_info_remote-device_detail`: an "all802" management address is a MAC as six bytes ("02 00 00 00 51 20"), which was captured as MGMT_ADDRESS "02". It now takes only ipv4/ipv6 addresses.
- `aruba_aoscx_show_lldp_neighbors-info_detail`: empty capability lines hit the Error rule and failed the parse. NEIGHBOR_INTERFACE held Port-Desc, so topology labelled links with descriptions. NEIGHBOR_INTERFACE is now the Port-ID, as on the other platforms, and Port-Desc moved to NEIGHBOR_INTERFACE_DESCRIPTION.
