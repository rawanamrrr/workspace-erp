# Says in plain words what works and what doesn't. Run it with:  /system/script/run check
:local bad 0
# Does an address answer? (the ping is run "as text", so its table doesn't fill the screen)
:local alive do={ :local t [:execute (":put (\"N\" . [/ping " . $1 . " count=4 interval=300ms])") as-string]; :return ([:typeof [:find $t "N0"]] = "nil") }
:put ""
:put "========== DigiSpace network check =========="

:if ([/system/identity/get name] = "SETUP-NOT-FINISHED") do={
  :put "PROBLEM  the setup stopped half way. Run the one setup command again (guide, part B)."; :set bad ($bad + 1)
} else={ :put "OK       router setup is complete" }

:if ([/interface/ethernet/get ether1 running]) do={ :put "OK       port 1: cable to the WE internet router" } else={
  :put "PROBLEM  port 1: no cable. Port 1 goes to any LAN port of the WE internet router."; :set bad ($bad + 1) }
:if ([/interface/ethernet/get ether3 running]) do={ :put "OK       port 3: cable to the Tenda" } else={
  :put "PROBLEM  port 3: no cable. Port 3 goes to a LAN port of the Tenda (not WAN), and the Tenda must be on."; :set bad ($bad + 1) }
:if ([/interface/ethernet/get ether4 running]) do={ :put "OK       port 4: cable to the second WE router" } else={
  :put "PROBLEM  port 4: no cable. Port 4 goes to a LAN port of the second WE router (ignore if it isn't used)."; :set bad ($bad + 1) }

:if ([$alive 1.1.1.1]) do={ :put "OK       internet works" } else={
  :put "PROBLEM  no internet. Does a phone get internet from the WE router itself? Check its package and lights."; :set bad ($bad + 1) }
:do { :resolve "www.google.com"; :put "OK       website names work" } on-error={
  :put "PROBLEM  website names don't work. Wait a minute and run the check again."; :set bad ($bad + 1) }

:local portal [/ip/hotspot/find name=visitors]
:if ([:len $portal] = 0) do={ :put "PROBLEM  the sign-in page is missing. Run the one setup command again."; :set bad ($bad + 1) } else={
  :if ([/system/device-mode/get hotspot] != true) do={
    :put "PROBLEM  the sign-in page is LOCKED by the factory, so visitors get no internet. To unlock it:"
    :put "           1. type   /system/device-mode/update hotspot=yes"
    :put "           2. within 5 minutes pull the router's power plug, count to 5, plug it back"; :set bad ($bad + 1)
  } else={
    :if ([/ip/hotspot/get $portal disabled] || [/ip/hotspot/get $portal invalid]) do={
      :put "PROBLEM  the sign-in page is off. Type   /ip/hotspot/enable visitors   and run the check again."; :set bad ($bad + 1)
    } else={
      :local whole 0
      :foreach f in=[/file/find name~"digispace-web/(login|alogin|rlogin|redirect)\\.html\$"] do={ :if ([/file/get $f size] > 0) do={ :set whole ($whole + 1) } }
      :if ($whole < 4) do={ /system/script/run pages; :put "OK       visitors get the sign-in page (it was damaged by a power cut: repaired now)" } else={
        :put "OK       visitors get the sign-in page" } } } }

:if ([$alive 10.77.0.2]) do={ :put "OK       the Tenda answers at 10.77.0.2" } else={
  :put "NOTE     the Tenda doesn't answer at 10.77.0.2. Fine if its Wi-Fi works; its page just can't be opened from reception." }
:if ([$alive 10.77.0.3]) do={ :put "OK       the second WE router answers at 10.77.0.3" } else={
  :put "NOTE     the second WE router doesn't answer at 10.77.0.3. Fine if its Wi-Fi works." }

:foreach other in=[/ip/dhcp-server/alert/find] do={
  :if ([:len [/ip/dhcp-server/alert/get $other unknown-server]] > 0) do={
    :put "PROBLEM  another device is giving out addresses on the Wi-Fi: DHCP is still ON in the Tenda or the second WE router."; :set bad ($bad + 1) } }

:if ([:len [/interface/bridge/host/find bridge=reception local=no]] > 0) do={ :put "OK       the reception computer is connected" } else={
  :put "PROBLEM  no computer on the reception side. The laptop's cable goes to port 2."; :set bad ($bad + 1) }
:if ([:len [/ip/dhcp-server/lease/find server=reception address=192.168.77.10 dynamic=no]] = 0) do={
  :put "NOTE     the reception laptop has no fixed address yet. Type   /system/script/run server" }
:put ("         signed in now: " . [:len [/ip/hotspot/active/find]] . "     visitor codes: " . [:len [/ip/hotspot/user/find comment~"workspace visit"]])

:if ($bad = 0) do={ :put "========== EVERYTHING IS FINE ==========" } else={ :put ("========== " . $bad . " PROBLEM(S), see above ==========") }
