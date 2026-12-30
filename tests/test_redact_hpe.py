"""
netlapse.redact on HPE platforms: AOS-CX, ArubaOS-Switch (ProCurve), Comware.

Line shapes: AOS-CX and ArubaOS-Switch from the sample captures in Oxidized's
test data, Comware from HPE/H3C command references. Values are made up; each
contains SEKRET, except the hex hashes in HASHES.
"""
import pytest

from netlapse.redact import load_rules, restore, scrub

KEY = b"test-hmac-key"
RULES = load_rules()
HASHES = ("1a" * 20, "2b" * 20)

AOSCX = """!
!Version ArubaOS-CX FL.10.10.1100
!export-password: default
hostname cx1
user admin group administrators password ciphertext AQBapSEKRETadmin==
user robot authorized-key ssh-rsa AAAAB3NzaPublic robot@host
ssh password-authentication
snmp-server community roSEKRET
snmp-server host 10.7.32.31 trap version v2c community trapSEKRET
snmpv3 user mon auth sha auth-pass ciphertext AQBauthSEKRET priv aes priv-pass ciphertext AQBprivSEKRET
radius-server host 10.0.0.1 key ciphertext AQBradSEKRET vrf mgmt
radius-server key plaintext radglobalSEKRET
tacacs-server host 10.0.0.2 key ciphertext AQBtacSEKRET
tacacs-server key tacbareSEKRET
ntp authentication-key 1 md5 ciphertext AQBntpSEKRET trusted
interface vlan10
    description password for the lab is on the wall
    ip ospf message-digest-key 1 md5 ciphertext AQBospfSEKRET
router bgp 65001
    neighbor 10.0.0.9 remote-as 65002
    neighbor 10.0.0.9 password ciphertext AQBbgpSEKRET
    address-family ipv4 unicast
        neighbor 10.0.0.9 send-community extended
"""

PROCURVE = f"""; JL322A Configuration Editor; Created on release #WC.16.11.0028
hostname "sw1"
include-credentials
allow-unsupported-transceiver
password complexity user-name-check
password manager user-name "manager" sha1
 "{HASHES[0]}"
password operator user-name "operator" plaintext "opSEKRET"
password port-access user-name "dot1x" sha256 "portSEKRET"
aaa authentication local-user "backup" group "backup" password sha1
 "{HASHES[1]}"
encrypt-credentials pre-shared-key plaintext "masterSEKRET"
encrypted-password manager user-name "manager" U2FsdSEKRETmgr=
snmp-server community "ro SEKRET" operator
snmp-server host 10.0.0.10 community "trapSEKRET" trap-level critical
snmpv3 user "mon" auth sha "authSEKRET" priv aes "privSEKRET"
radius-server host 10.0.0.20 key "radSEKRET"
radius-server encrypted-key "U2FsdSEKRETradglobal="
tacacs-server host 10.0.0.21 encrypted-key "U2FsdSEKRETtac="
tacacs-server key "tacglobalSEKRET"
sntp authentication key-id 1 authentication-mode md5 key-value "sntpSEKRET"
aaa port-access supplicant 1 identity "supp-user" secret "suppSEKRET"
key-chain "ospf-auth"
   key 1
      key-string "chainSEKRET"
macsec policy "p"
   mode pre-shared-key ckn 37c9c2c45ddd cak "cakSEKRET"
"""

COMWARE = """#
 version 7.1.070, Release 3507
 sysname cw1
#
 password-control length 12
 super password role network-admin hash $h$6$superSEKRET==
 super password level 3 cipher c5superSEKRET
#
local-user admin class manage
 password hash $h$6$adminSEKRET==
local-user guest class network
 password cipher $c$3$guestSEKRET==
 password simple plainSEKRET
#
 snmp-agent community read cipher $c$3$roSEKRET==
 snmp-agent community write rwSEKRET acl 2001
 snmp-agent community simple rbacSEKRET user-role network-operator
 snmp-agent usm-user v2c v2SEKRET grp
 snmp-agent usm-user v3 mon grp cipher authentication-mode sha $c$3$authSEKRET privacy-mode aes128 $c$3$privSEKRET
 snmp-agent usm-user v3 mon2 grp simple authentication-mode sha authplainSEKRET privacy-mode aes128 privplainSEKRET
 snmp-agent usm-user v3 mon user-role network-operator
 snmp-agent target-host trap address udp-domain 10.0.0.5 params securityname trapSEKRET v2c
 snmp-agent target-host trap address udp-domain 10.0.0.6 params securityname monuser v3 privacy
#
radius scheme r1
 primary authentication 10.0.0.1 key cipher $c$3$radSEKRET==
 key accounting simple acctSEKRET
#
interface Vlan-interface10
 ospf authentication-mode md5 1 cipher $c$3$ospfSEKRET
 ospf authentication-mode simple plain ospfplainSEKRET
 vrrp vrid 1 authentication-mode md5 vrrpSEKRET
#
bgp 65001
 peer 10.0.0.9 password cipher $c$3$bgpSEKRET
 peer 10.0.0.9 advertise-community
#
 ntp-service authentication-keyid 1 authentication-mode md5 cipher $c$3$ntpSEKRET
keychain OSPF_AUTH mode absolute
 key 1
  key-string cipher $c$3$chainSEKRET==
#
user-interface vty 0 4
 authentication-mode scheme
 set authentication password cipher $c$3$vtySEKRET
#
 ssh2 algorithm cipher aes128-ctr aes256-ctr
"""

CASES = [("aruba_aoscx", AOSCX), ("hp_procurve", PROCURVE), ("hp_comware", COMWARE)]


def has_secret(line):
    return "SEKRET" in line or any(h in line for h in HASHES)


@pytest.mark.parametrize("eol", ["\n", "\r\n"], ids=["lf", "crlf"])
@pytest.mark.parametrize("mode", ["precise", "aggressive"])
@pytest.mark.parametrize("platform,text", CASES, ids=[c[0] for c in CASES])
def test_nothing_left_and_restores(platform, text, mode, eol):
    text = text.replace("\n", eol)
    r = scrub(text, platform, mode, KEY, RULES)
    assert [ln for ln in r.text.splitlines() if has_secret(ln)] == []
    assert restore(r.text, r.secrets) == text
    assert r.leaks == []


@pytest.mark.parametrize("mode", ["precise", "aggressive"])
@pytest.mark.parametrize("platform,text", CASES, ids=[c[0] for c in CASES])
def test_lines_without_secrets_are_untouched(platform, text, mode):
    r = scrub(text, platform, mode, KEY, RULES)
    for before, after in zip(text.splitlines(), r.text.splitlines()):
        assert has_secret(before) or before == after


def test_context_around_the_value_is_kept():
    cx = scrub(AOSCX, "aruba_aoscx", "precise", KEY, RULES).text
    assert "radius-server host 10.0.0.1 key ciphertext <<nl:s:" in cx and ">> vrf mgmt\n" in cx
    pc = scrub(PROCURVE, "hp_procurve", "precise", KEY, RULES).text
    assert "ckn 37c9c2c45ddd cak <<nl:s:" in pc and 'user-name "operator" plaintext <<nl:s:' in pc
    cw = scrub(COMWARE, "hp_comware", "precise", KEY, RULES).text
    assert "cipher authentication-mode sha <<nl:s:" in cw and "securityname monuser v3 privacy" in cw


@pytest.mark.parametrize("platform,line", [
    ("aruba_aoscx", "some-new-feature ciphertext-key plaintext"),
    ("aruba_aoscx", "vendor shared-secret newSEKRET"),
    ("hp_procurve", "vendor shared-secret newSEKRET"),
    ("hp_comware", "vendor shared-secret newSEKRET")])
def test_unknown_forms_are_reported_without_the_value(platform, line):
    r = scrub(line + "\n", platform, "precise", KEY, RULES)
    assert len(r.leaks) == 1 and "SEKRET" not in r.leaks[0].head


def test_hpe_patterns_stay_in_their_families():
    line = "plaintext something\n"
    assert scrub(line, "arista_eos", "aggressive", KEY, RULES).text == line
    assert scrub(line, "juniper_junos", "aggressive", KEY, RULES).text == line
