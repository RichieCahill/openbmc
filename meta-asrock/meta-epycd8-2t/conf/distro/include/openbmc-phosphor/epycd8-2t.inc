# Resolve these after bitbake -R has selected the profile. A conditional
# require would read phosphor-no-webui.inc before the post-config file.
DISTRO_FEATURES:append = "${@' phosphor-no-webui' if d.getVar('EPYCD8_FULL') != '1' else ''}"
DISTROOVERRIDES:append = "${@':df-phosphor-no-webui' if d.getVar('EPYCD8_FULL') != '1' else ''}"
# Mirror phosphor-no-ipmi-rmcp.inc only in profiles without network IPMI.
DISTRO_FEATURES:append = "${@'' if d.getVar('EPYCD8_BOARD') == '1' else ' phosphor-no-ipmi-rmcp'}"
DISTROOVERRIDES:append = "${@'' if d.getVar('EPYCD8_BOARD') == '1' else ':df-phosphor-no-ipmi-rmcp'}"
BAD_RECOMMENDATIONS:append = "${@'' if d.getVar('EPYCD8_BOARD') == '1' else ' pam-ipmi'}"
