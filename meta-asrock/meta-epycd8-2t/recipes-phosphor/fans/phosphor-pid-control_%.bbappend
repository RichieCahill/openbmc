# Use the board policy without the optional manual IPMI override provider.
EXTRA_OEMESON:append:epycd8-2t = " -Dipmi=disabled"
HOSTIPMI_PROVIDER_LIBRARY:epycd8-2t = ""
DEPENDS:remove:epycd8-2t = "phosphor-ipmi-host"

# Request the configured fail-safe duty on an orderly controller shutdown.
PACKAGECONFIG:append:epycd8-2t = "${@' offline-failsafe' if d.getVar('EPYCD8_FULL') == '1' else ''}"
