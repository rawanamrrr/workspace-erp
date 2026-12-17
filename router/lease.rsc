# Runs each time a visitor's device gets an address, just before it opens the sign-in page.
:if ($leaseBound = 1) do={
  :local whole 0
  :foreach f in=[/file/find name~"digispace-web/(login|alogin|rlogin|redirect)\\.html\$"] do={ :if ([/file/get $f size] > 0) do={ :set whole ($whole + 1) } }
  :if ($whole < 4) do={ :log warning "DigiSpace: sign-in pages were damaged by a power cut, repairing"; /system/script/run pages }
}
