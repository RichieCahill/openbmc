# The emulation profile only needs the DT-bound TMP105.
PACKAGECONFIG:epycd8-2t = "hwmontempsensor ${@'fansensor adcsensor' if d.getVar('EPYCD8_FULL') == '1' else ''}"
FILESEXTRAPATHS:prepend := "${THISDIR}/${BPN}:"
SRC_URI:append:epycd8-2t = "${@' file://0001-Use-full-duty-on-an-invalid-initial-PWM-read.patch file://0002-Respect-DT-ownership-before-hwmon-probes.patch' if d.getVar('EPYCD8_FULL') == '1' else ''}"
