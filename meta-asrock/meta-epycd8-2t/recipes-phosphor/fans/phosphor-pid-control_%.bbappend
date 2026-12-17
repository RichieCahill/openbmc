# The offline image has no IPMI control path. Skip the manual fan provider.
EXTRA_OEMESON:append:epycd8-2t = " -Dipmi=disabled"
HOSTIPMI_PROVIDER_LIBRARY:epycd8-2t = ""
DEPENDS:remove:epycd8-2t = "phosphor-ipmi-host"
