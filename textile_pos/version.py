"""This program's version. Raise it before every build you send out (e.g. 1.0.0 -> 1.0.1).
scripts/build_release.ps1 reads it, stamps it on the installer, and the in-app updater uses
it to refuse installing the same or an older version."""
APP_VERSION = "1.0.0"
