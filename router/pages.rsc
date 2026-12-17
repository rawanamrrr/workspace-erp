# Writes the visitors' sign-in pages as files. They are kept here, in the router's settings,
# because a power cut soon after the files are written leaves them EMPTY, while settings survive.
# It runs during the setup, and again by itself when a visitor joins and a page is found empty.
:global dsPagesBusy
:if ($dsPagesBusy != true) do={
  :set dsPagesBusy true
  :onerror why in={
    :local web "digispace-web"
    :if ([:len [/file/find name="flash" type="directory"]] > 0) do={ :set web "flash/digispace-web" }
    :if ([:len [/file/find name=$web]] = 0) do={ /file/add name=$web type=directory }
    :foreach f in=[/file/find name~"^$web/"] do={ /file/remove $f }
@@LOGIN_PAGES@@
    /ip/hotspot/profile/set [find name=digispace] html-directory-override=$web
    :log info "DigiSpace: sign-in pages written"
  } do={ :log error ("DigiSpace: could not write the sign-in pages: " . $why) }
  :set dsPagesBusy false
}
