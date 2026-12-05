"""
netlapse.redact: secrets scrubbed into tokens, restored byte for byte.

Fixture configs are synthetic. Every secret value contains "SEKRET" (or is
a $9$/$6$/hash string listed in SECRET_VALUES) so the tests can assert that
none survives scrubbing.
"""
import pytest

from netlapse.redact import ScrubError, load_rules, restore, scrub

KEY = b"test-hmac-key"
RULES = load_rules()

EOS = """! Command: show running-config
! device: leaf1 (DCS-7050SX3-48YC8, EOS-4.28.3M)
!
service routing protocols model multi-agent
!
hostname leaf1
!
snmp-server community roSEKRET ro
snmp-server host 10.9.9.9 vrf MGMT version 2c trapSEKRET
snmp-server user nms nmsgroup v3 auth sha 0xauthSEKRET priv aes 0xprivSEKRET
!
tacacs-server key 7 070C285F4D06SEKRET
tacacs-server host 10.1.1.10 key 7 0822455D0A16SEKRET
!
aaa authentication login default group tacacs+ local
!
username admin privilege 15 role network-admin secret sha512 $6$saltSEKRET$hashhashhash
username netops privilege 15 secret 5 $1$abSEKRET$xyz
enable password sha512 $6$enSEKRET$enablehash
!
interface Ethernet1
   description uplink to spine1 password-free zone
   ip ospf authentication-key 7 ospfSEKRET
   ip ospf message-digest-key 1 md5 7 md5SEKRET
!
router bgp 65001
   neighbor SPINE peer group
   neighbor SPINE password 7 bgpSEKRET==
   neighbor SPINE send-community extended
   neighbor 10.0.0.1 password plainSEKRET
!
ntp authentication-key 1 md5 7 ntpSEKRET
service unsupported-transceiver CORP licSEKRET
!
service password-encryption
!
end
"""

JUNOS = """## Last commit: 2026-11-30 12:00:00 UTC by speterman
set version 13.3R9.13
set system host-name edge01.iad1
set system root-authentication encrypted-password "$6$rootSEKRET$roothash"
set system login user speterman class super-user
set system login user speterman authentication encrypted-password "$6$userSEKRET$userhash"
set system login password minimum-length 10
set system services ssh root-login deny-password
set system tacplus-server 10.1.1.10 secret "$9$tacSEKRETabc"
set snmp community roSEKRET authorization read-only
set snmp trap-group traps targets 10.9.9.9
set snmp v3 usm local-engine user nms authentication-sha authentication-key "$9$snmpauthSEKRET"
set protocols bgp group TRANSIT neighbor 64.4.242.190 authentication-key "$9$bgpSEKRETxyz"
set protocols ospf area 0.0.0.0 interface ae0.0 authentication md5 1 key "$9$ospfSEKRET"
set policy-options community KENTIK members 6169:100
set system archival configuration archive-sites "scp://backup:scpSEKRET@10.4.4.4/configs"
set policy-options policy-statement announce_kentik term 1 then community add KENTIK
"""

IOS = """!
version 15.2
service password-encryption
hostname core1
!
enable secret 5 $1$enSEKRET$abc
!
username admin privilege 15 secret 9 $9$adminSEKRET
username old password 7 0822455DSEKRET
!
key chain OSPF
 key 1
  key-string 7 keychainSEKRET
!
tacacs server TAC1
 address ipv4 10.1.1.10
 key 7 tacblockSEKRET
!
snmp-server community roSEKRET RO
!
line vty 0 4
 password 7 vtySEKRET
line con 0
 password plainvtySEKRET
!
crypto isakmp key 6 ikeSEKRET address 0.0.0.0
crypto keyring KR
 pre-shared-key address 10.2.2.2 key ringSEKRET
crypto ikev2 keyring KR2
 peer P
  pre-shared-key local 6 ikev2SEKRET
!
interface Vlan10
 vrrp 1 authentication text vrrpSEKRET
 standby 1 authentication hsrpSEKRET
 standby 2 authentication md5 key-string 7 hsrpmd5SEKRET
interface Serial0
 ppp chap password 7 chapSEKRET
router isis
 domain-password isisSEKRET
!
aaa server radius dynamic-author
 client 10.3.3.3 server-key 7 dynSEKRET
dot11 ssid CORP
 wpa-psk ascii 7 wpaSEKRET
archive
 path ftp://backup:ftpSEKRET@10.4.4.4/core1
!
end
"""

NXOS = """version 9.3(8)
hostname nx1
username admin password 5 $5$adminSEKRET$hash role network-admin
snmp-server user nms network-admin auth sha 0xnxauthSEKRET priv aes-128 0xnxprivSEKRET localizedkey
snmp-server community roSEKRET group network-operator
snmp-server host 10.9.9.9 traps version 2c hostSEKRET udp-port 162
snmp-server host 10.9.9.9 use-vrf management
snmp-server mib community-map mapSEKRET context ctx1
"""

CASES = [("arista_eos", EOS), ("juniper_junos", JUNOS), ("cisco_ios", IOS), ("cisco_nxos", NXOS)]


@pytest.mark.parametrize("platform,text", CASES)
@pytest.mark.parametrize("mode", ["precise", "aggressive"])
def test_round_trip_and_no_secret_left(platform, text, mode):
    r = scrub(text, platform, mode, KEY, RULES)
    assert restore(r.text, r.secrets) == text
    assert "SEKRET" not in r.text, [l for l in r.text.splitlines() if "SEKRET" in l]
    assert r.leaks == []


@pytest.mark.parametrize("platform,text", CASES)
def test_precise_keeps_line_structure(platform, text):
    r = scrub(text, platform, "precise", KEY, RULES)
    assert r.text.count("\n") == text.count("\n")
    assert "<<nl:l:" not in r.text
    # Lines without secrets are untouched.
    for before, after in zip(text.splitlines(), r.text.splitlines()):
        if "SEKRET" not in before:
            assert before == after


def test_precise_keeps_context_around_secret():
    r = scrub(EOS, "arista_eos", "precise", KEY, RULES)
    lines = r.text.splitlines()
    assert any(l.startswith("   neighbor SPINE password 7 <<nl:s:") for l in lines)
    assert any(l.startswith("snmp-server user nms nmsgroup v3 auth sha <<nl:s:") and " priv aes <<nl:s:" in l
               for l in lines)


def test_nxos_snmp_host_keyword_not_taken_as_community():
    r = scrub(NXOS, "cisco_nxos", "precise", KEY, RULES)
    assert "snmp-server host 10.9.9.9 use-vrf management" in r.text.splitlines()
    assert any(l.startswith("snmp-server host 10.9.9.9 traps version 2c <<nl:s:") and l.endswith(" udp-port 162")
               for l in r.text.splitlines())


def test_not_secret_lines_untouched_in_aggressive():
    r = scrub(EOS + JUNOS, "arista_eos", "aggressive", KEY, RULES)
    for keep in ("service password-encryption", "   neighbor SPINE send-community extended",
                 "   description uplink to spine1 password-free zone"):
        assert keep in r.text.splitlines(), keep
    j = scrub(JUNOS, "juniper_junos", "aggressive", KEY, RULES)
    for keep in ("set system login password minimum-length 10",
                 "set system services ssh root-login deny-password",
                 "set policy-options community KENTIK members 6169:100"):
        assert keep in j.text.splitlines(), keep


def test_aggressive_keeps_indentation():
    r = scrub(EOS, "arista_eos", "aggressive", KEY, RULES)
    assert any(l.startswith("   <<nl:l:") for l in r.text.splitlines())


def test_tokens_stable_and_rotation_visible():
    a = scrub(EOS, "arista_eos", "precise", KEY, RULES)
    b = scrub(EOS, "arista_eos", "precise", KEY, RULES)
    assert a.text == b.text
    rotated = EOS.replace("bgpSEKRET==", "bgpSEKRET2==")
    c = scrub(rotated, "arista_eos", "precise", KEY, RULES)
    changed = [(x, y) for x, y in zip(a.text.splitlines(), c.text.splitlines()) if x != y]
    assert len(changed) == 1 and "neighbor SPINE password 7" in changed[0][0]
    # Different key, different tokens: nothing to correlate across instances.
    assert scrub(EOS, "arista_eos", "precise", b"other", RULES).text != a.text


def test_leak_check_reports_unknown_secret_without_echoing_it():
    text = EOS + "aaa group server shared-secret vendorSEKRET\n"
    r = scrub(text, "arista_eos", "precise", KEY, RULES)
    assert len(r.leaks) == 1
    assert "SEKRET" not in r.leaks[0].head
    assert r.leaks[0].line_no == text.count("\n")
    assert "SEKRET" not in scrub(text, "arista_eos", "aggressive", KEY, RULES).text


JUNOS_POLICY = """set policy-options prefix-list snmp-community 10.0.0.0/8
set firewall family inet filter control_plane_v4 term accept-snmp from prefix-list snmp-community
set policy-options policy-statement INTO-IBGP-UNIFIED term EXPLICIT-LEAK-COMMUNITY from community LEAK
set policy-options policy-statement ipfabric-in term 10 from community DRT-VIPS
set routing-options aggregate route 10.0.0.0/8 community 6169:35001
set routing-options rib inet6.0 static route ::/0 community 6169:100
set security authentication-key-chains key-chain BFD key 0 key-name bfdkey
set security authentication-key-chains key-chain BFD key 0 start-time "2026-1-1.00:00:00 +0000"
set security authentication-key-chains key-chain BFD key 0 secret "$9$chainSEKRET"
set snmp community roSEKRET authorization read-only
"""


def test_junos_bgp_communities_are_not_leaks():
    r = scrub(JUNOS_POLICY, "juniper_junos", "precise", KEY, RULES)
    assert r.leaks == []
    assert "SEKRET" not in r.text
    assert r.value_tokens == 2
    a = scrub(JUNOS_POLICY, "juniper_junos", "aggressive", KEY, RULES)
    assert "SEKRET" not in a.text
    assert a.text.splitlines()[:8] == JUNOS_POLICY.splitlines()[:8]


def test_bare_unsupported_transceiver_is_not_a_leak():
    r = scrub("service unsupported-transceiver\nservice unsupported-transceiver CORP licSEKRET\n",
              "arista_eos", "precise", KEY, RULES)
    assert r.leaks == [] and r.value_tokens == 1 and "SEKRET" not in r.text
    assert r.text.startswith("service unsupported-transceiver\n")


def test_crlf_and_no_trailing_newline():
    text = EOS.replace("\n", "\r\n").rstrip("\r\n")
    for mode in ("precise", "aggressive"):
        r = scrub(text, "arista_eos", mode, KEY, RULES)
        assert restore(r.text, r.secrets) == text


def test_off_is_identity():
    r = scrub(EOS, "arista_eos", "off", KEY, RULES)
    assert r.text == EOS and r.secrets == {}


def test_existing_token_text_refused():
    with pytest.raises(ScrubError):
        scrub("hostname <<nl:s:0123456789abcdef>>\n", "arista_eos", "precise", KEY, RULES)


def test_restore_refuses_missing_secret():
    r = scrub(EOS, "arista_eos", "precise", KEY, RULES)
    partial = dict(list(r.secrets.items())[1:])
    with pytest.raises(KeyError):
        restore(r.text, partial)
