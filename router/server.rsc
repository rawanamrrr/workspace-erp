# Gives the computer on port 2 the address 192.168.77.10 for good, so the other reception
# computers always find the program at the same place. Run it with:  /system/script/run server
:local mac ""
:foreach h in=[/interface/bridge/host/find bridge=reception on-interface=ether2 local=no] do={ :set mac [/interface/bridge/host/get $h mac-address] }
:if ([:len $mac] = 0) do={
  :put "PROBLEM  no computer on port 2. Connect the reception laptop's cable there, wait 10 seconds and run this again."
} else={
  :foreach l in=[/ip/dhcp-server/lease/find server=reception] do={
    :if (([/ip/dhcp-server/lease/get $l mac-address] = $mac) || ([/ip/dhcp-server/lease/get $l address] = 192.168.77.10)) do={ /ip/dhcp-server/lease/remove $l } }
  /ip/dhcp-server/lease/add server=reception mac-address=$mac address=192.168.77.10 comment="the DigiSpace server laptop"
  :put ("OK       the computer on port 2 (" . $mac . ") now always gets the address 192.168.77.10")
  :put "         Now unplug its network cable, count to 5 and plug it back in."
}
