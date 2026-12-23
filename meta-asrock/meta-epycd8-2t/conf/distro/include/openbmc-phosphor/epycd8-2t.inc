# Resolve these after bitbake -R has selected the profile. A conditional
# require would read phosphor-no-webui.inc before the post-config file.
DISTRO_FEATURES:append = "${@' phosphor-no-webui' if d.getVar('EPYCD8_FULL') != '1' else ''}"
DISTROOVERRIDES:append = "${@':df-phosphor-no-webui' if d.getVar('EPYCD8_FULL') != '1' else ''}"
require conf/distro/include/phosphor-no-ipmi-rmcp.inc
