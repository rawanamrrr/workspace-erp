# DigiSpace - complete setup of a MikroTik hEX (RB750Gr3) for a workspace with visitor Wi-Fi.
#
# This is the TEMPLATE: it holds no passwords. "python scripts/make_site_kit.py" fills in the
# @@...@@ words and writes the file that goes on the flash drive.
#
# It expects an EMPTY router. One command wipes the router and runs this by itself:
#   /system/reset-configuration no-defaults=yes skip-backup=yes run-after-reset=digispace-router.rsc
# Running the same command again is always safe: it starts over from zero.
#
#   port 1  the WE router (internet)
#   port 2  the reception laptop            reception side, 192.168.77.x
#   port 3  the Tenda access point          visitors' side, 10.77.x.x
#   port 4  the second WE router as a       visitors' side, 10.77.x.x
#           second access point
#   port 5  spare, reception side (a second office computer)
#
# The router's name shows how far it got: "SETUP-NOT-FINISHED" until the very last line.

{
:local place "@@PLACE@@"
:local adminName "@@ADMIN_USER@@"
:local adminPass "@@ADMIN_PASSWORD@@"
:local systemName "@@SYSTEM_USER@@"
:local systemPass "@@SYSTEM_PASSWORD@@"

:log info "DigiSpace: setup started"
/system/identity/set name="SETUP-NOT-FINISHED"

# After a reset the ports can take a moment to appear.
:local wait 0
:while (([:len [/interface/ethernet/find]] < 5) && ($wait < 40)) do={ :delay 1s; :set wait ($wait + 1) }
:delay 3s

# ---------------------------------------------------------------- names, ports and the two sides
/interface/ethernet/set [find default-name=ether1] comment="1 - INTERNET: the WE router"
/interface/ethernet/set [find default-name=ether2] comment="2 - RECEPTION laptop"
/interface/ethernet/set [find default-name=ether3] comment="3 - Wi-Fi: Tenda"
/interface/ethernet/set [find default-name=ether4] comment="4 - Wi-Fi: second WE router"
/interface/ethernet/set [find default-name=ether5] comment="5 - RECEPTION spare"

/interface/bridge/add name=reception protocol-mode=rstp comment="Reception side"
/interface/bridge/add name=visitors protocol-mode=rstp comment="Visitors' Wi-Fi side"
/interface/bridge/port/add bridge=reception interface=ether2
/interface/bridge/port/add bridge=reception interface=ether5
# The same "horizon" number on both: a visitor on one access point can never reach a visitor on
# the other one, only the internet.
/interface/bridge/port/add bridge=visitors interface=ether3 horizon=1
/interface/bridge/port/add bridge=visitors interface=ether4 horizon=1

/interface/list/add name=WAN comment="the internet side"
/interface/list/add name=RECEPTION comment="may manage the router"
/interface/list/add name=VISITORS comment="internet only"
/interface/list/member/add list=WAN interface=ether1
/interface/list/member/add list=RECEPTION interface=reception
/interface/list/member/add list=VISITORS interface=visitors

# ---------------------------------------------------------------- addresses
/ip/address/add address=192.168.77.1/24 interface=reception
/ip/address/add address=10.77.0.1/22 interface=visitors
:if ([:len [/ip/dhcp-client/find interface=ether1]] = 0) do={
  /ip/dhcp-client/add interface=ether1 use-peer-dns=yes use-peer-ntp=no add-default-route=yes disabled=no comment="internet from the WE router"
}
/ip/pool/add name=reception ranges=192.168.77.50-192.168.77.200
/ip/pool/add name=visitors ranges=10.77.0.100-10.77.3.250
/ip/dhcp-server/add name=reception interface=reception address-pool=reception lease-time=1d disabled=no
/ip/dhcp-server/add name=visitors interface=visitors address-pool=visitors lease-time=2h disabled=no
/ip/dhcp-server/network/add address=192.168.77.0/24 gateway=192.168.77.1 dns-server=192.168.77.1
/ip/dhcp-server/network/add address=10.77.0.0/22 gateway=10.77.0.1 dns-server=10.77.0.1
# Notices an access point that still gives out addresses of its own (its DHCP was left on).
/ip/dhcp-server/alert/add interface=visitors valid-server=[/interface/bridge/get visitors mac-address] alert-timeout=10m disabled=no
/ip/dns/set allow-remote-requests=yes servers=1.1.1.1,8.8.8.8

# ---------------------------------------------------------------- internet sharing
/ip/firewall/nat/add chain=srcnat out-interface-list=WAN action=masquerade comment="internet for reception and visitors"
/ip/firewall/nat/add chain=srcnat src-address=192.168.77.0/24 dst-address=10.77.0.2-10.77.0.3 action=masquerade comment="reception can open the access points' own pages"

# ---------------------------------------------------------------- firewall
/ip/firewall/address-list/add list=private address=10.0.0.0/8
/ip/firewall/address-list/add list=private address=172.16.0.0/12
/ip/firewall/address-list/add list=private address=192.168.0.0/16
/ip/firewall/address-list/add list=private address=100.64.0.0/10
/ip/firewall/address-list/add list=private address=169.254.0.0/16

# To the router itself.
/ip/firewall/filter/add chain=input connection-state=established,related,untracked action=accept comment="replies"
/ip/firewall/filter/add chain=input connection-state=invalid action=drop comment="broken packets"
/ip/firewall/filter/add chain=input in-interface-list=RECEPTION action=accept comment="reception side manages the router"
/ip/firewall/filter/add chain=input in-interface-list=VISITORS protocol=udp dst-port=53,67 action=accept comment="visitors: names and addresses"
/ip/firewall/filter/add chain=input in-interface-list=VISITORS protocol=tcp dst-port=53 action=accept comment="visitors: names"
/ip/firewall/filter/add chain=input in-interface-list=VISITORS dst-address=10.77.0.1 protocol=icmp limit=20,40:packet action=accept comment="visitors: ping"
/ip/firewall/filter/add chain=input action=drop comment="nobody else talks to the router (internet side, visitors)"

# Through the router.
/ip/firewall/filter/add chain=forward connection-state=established,related,untracked action=accept comment="replies"
/ip/firewall/filter/add chain=forward connection-state=invalid action=drop comment="broken packets"
/ip/firewall/filter/add chain=forward in-interface-list=RECEPTION out-interface-list=WAN action=accept comment="reception -> internet"
/ip/firewall/filter/add chain=forward in-interface-list=RECEPTION dst-address=10.77.0.2-10.77.0.3 action=accept comment="reception -> the access points' own pages"
/ip/firewall/filter/add chain=forward in-interface-list=VISITORS src-address=10.77.0.2-10.77.0.3 action=drop comment="the access points' addresses get no internet, so borrowing one is useless"
/ip/firewall/filter/add chain=forward in-interface-list=VISITORS dst-address-list=private action=drop comment="visitors never reach reception, the WE router or each other"
/ip/firewall/filter/add chain=forward in-interface-list=VISITORS protocol=tcp dst-port=25 action=drop comment="no junk mail from visitors"
/ip/firewall/filter/add chain=forward in-interface-list=VISITORS protocol=tcp connection-state=new connection-limit=400,32 action=drop comment="one device can't flood the line"
# "hotspot=auth" = a code was accepted. If the sign-in page ever stops running, nobody matches this
# and visitors get nothing, instead of everybody getting free internet.
/ip/firewall/filter/add chain=forward in-interface-list=VISITORS hotspot=auth out-interface-list=WAN action=accept comment="visitors -> internet, only after their code"
/ip/firewall/filter/add chain=forward action=drop comment="nothing else"

# Before the code is entered: enough for the login page, too little for guessing codes or for
# smuggling internet through name lookups.
# Guessing codes: a device gets 15 quick tries, then 6 a minute, however many connections it opens.
/ip/firewall/filter/add chain=pre-hs-input protocol=tcp dst-port=64873 content="username=" dst-limit=6/1m,15,src-address/10m action=return comment="codes: normal use"
/ip/firewall/filter/add chain=pre-hs-input protocol=tcp dst-port=64873 content="username=" action=drop comment="codes: somebody is guessing"
/ip/firewall/filter/add chain=pre-hs-input protocol=tcp dst-port=64873 connection-state=new connection-limit=20,32 action=drop comment="login page: too many at once from one device"
/ip/firewall/filter/add chain=pre-hs-input protocol=tcp dst-port=64873 connection-state=new dst-limit=2,100,src-address/5m action=return comment="login page: normal use"
/ip/firewall/filter/add chain=pre-hs-input protocol=tcp dst-port=64873 connection-state=new action=drop comment="login page: too many tries"
/ip/firewall/filter/add chain=pre-hs-input protocol=udp dst-port=64872 hotspot=!auth dst-limit=25,60,src-address/1m action=return comment="names before login: normal use"
/ip/firewall/filter/add chain=pre-hs-input protocol=udp dst-port=64872 hotspot=!auth action=drop comment="names before login: too many"

# The rules above are IPv4 only; IPv6 would walk around them, so it is off and closed.
/ipv6/settings/set disable-ipv6=yes
/ipv6/firewall/filter/add chain=input in-interface-list=!RECEPTION action=drop
/ipv6/firewall/filter/add chain=forward action=drop

# ---------------------------------------------------------------- visitors' Wi-Fi: login by code
# All visitors together. Until the line speed is filled in there is no common limit:
#   /queue/simple/set visitors max-limit=9M/45M      (90% of the measured upload/download)
/queue/simple/add name=visitors target=visitors max-limit=0/0 comment="all visitors together: upload/download, 90% of the line"

/ip/hotspot/profile/add name=digispace hotspot-address=10.77.0.1 dns-name="" login-by=cookie,http-chap,http-pap,mac-cookie http-cookie-lifetime=1d
# The sign-in pages, and the two small scripts that keep them healthy (see router/pages.rsc).
/system/script/add name=pages policy=ftp,read,write,test,sensitive dont-require-permissions=yes source="@@PAGES@@"
/system/script/run pages
/ip/dhcp-server/set [find name=visitors] lease-script="@@LEASE@@"
/ip/hotspot/user/profile/add name=digispace shared-users=2 rate-limit="3M/10M" idle-timeout=none keepalive-timeout=10m add-mac-cookie=yes mac-cookie-timeout=1d status-autorefresh=1m parent-queue=visitors
# A group shares one code: digispace-4 is for 4 people, two devices each. The program picks the size.
:for people from=2 to=20 do={ /ip/hotspot/user/profile/add copy-from=digispace name=("digispace-" . $people) shared-users=($people * 2) }
# Staff and owner: one private code with no limit. Also handy for testing the Wi-Fi from a phone.
/ip/hotspot/user/add name="@@STAFF_CODE@@" password="@@STAFF_CODE@@" profile=digispace-10 comment="staff, no limit"
/ip/hotspot/add name=visitors interface=visitors profile=digispace address-pool=none idle-timeout=none keepalive-timeout=10m addresses-per-mac=2 disabled=no
/ip/hotspot/ip-binding/add address=10.77.0.2 type=bypassed comment="Tenda access point"
/ip/hotspot/ip-binding/add address=10.77.0.3 type=bypassed comment="second WE router as access point"

# ---------------------------------------------------------------- closing every door not used
# Each line is tried on its own: a name that a RouterOS version doesn't know is noted in the log
# and the setup carries on. The firewall above already blocks these doors either way.
:local try do={ :do { [[:parse $1]] } on-error={ :log warning ("DigiSpace: not available in this version: " . $1) } }
$try "/ip/service/disable [find where name=telnet]"
$try "/ip/service/disable [find where name=ftp]"
$try "/ip/service/disable [find where name=ssh]"
$try "/ip/service/disable [find where name=api]"
$try "/ip/service/disable [find where name=api-ssl]"
$try "/ip/service/disable [find where name=www-ssl]"
$try "/ip/service/set www disabled=no port=80"
$try "/ip/service/set winbox disabled=no port=8291"
$try "/ip/service/set www available-from=192.168.77.0/24"
$try "/ip/service/set winbox available-from=192.168.77.0/24"
$try "/tool/mac-server/set allowed-interface-list=none"
$try "/tool/mac-server/mac-winbox/set allowed-interface-list=RECEPTION"
$try "/tool/mac-server/ping/set enabled=no"
$try "/ip/neighbor/discovery-settings/set discover-interface-list=RECEPTION"
$try "/tool/bandwidth-server/set enabled=no"
$try "/ip/upnp/set enabled=no"
$try "/ip/proxy/set enabled=no"
$try "/ip/socks/set enabled=no"
$try "/ip/smb/set enabled=no"
$try "/tool/romon/set enabled=no"
$try "/ip/cloud/set update-time=no"

# ---------------------------------------------------------------- "what is wrong?" in one command
#   /system/script/run check
/system/script/add name=check policy=read,write,test source="@@CHECK@@"
# The reception laptop always at 192.168.77.10:  /system/script/run server
/system/script/add name=server policy=read,write,test source="@@SERVER@@"

# ---------------------------------------------------------------- clock
/system/clock/set time-zone-autodetect=no time-zone-name=Africa/Cairo
/system/ntp/client/servers/add address=time.cloudflare.com
/system/ntp/client/servers/add address=pool.ntp.org
/system/ntp/client/set enabled=yes

# ---------------------------------------------------------------- who may log in
# The program gets its own name with just enough rights to make codes and read usage. It can't
# open WinBox, change passwords or restart the router, and works from the reception side only.
/user/group/add name=digispace-system policy=read,write,api,rest-api
/user/add name=$systemName group=digispace-system password=$systemPass address=192.168.77.0/24 comment="the DigiSpace program"
/user/add name=$adminName group=full password=$adminPass comment="the person who looks after the network"
/user/remove [find name="admin"]

# ---------------------------------------------------------------- done
/system/identity/set name=$place
:log info "DigiSpace: setup finished"
:put "DigiSpace: setup finished"

# Newer routers leave the factory with the sign-in page ("hotspot") locked. Unlocking has to be
# confirmed by a person at the router: the power must be unplugged within 5 minutes of this line.
:if ([/system/device-mode/get hotspot] != true) do={
  :log warning "DigiSpace: the sign-in page is locked by the factory. UNPLUG THE POWER NOW, then plug it back."
  :execute "/system/device-mode/update hotspot=yes"
}
}
