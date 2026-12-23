SUMMARY = "EPYCD8-2T emulator bring-up guard and sensor test"
LICENSE = "MIT"
LIC_FILES_CHKSUM = "file://${COMMON_LICENSE_DIR}/MIT;md5=0835ade698e0bcf8506ecda2f7b4f302"
COMPATIBLE_MACHINE = "^epycd8-2t$"
PACKAGE_ARCH = "${MACHINE_ARCH}"
SRC_URI = "file://epycd8-lab.service file://epycd8-lab"
S = "${UNPACKDIR}"
inherit systemd
SYSTEMD_SERVICE:${PN} = "epycd8-lab.service"

do_install() {
    install -D -m 0755 ${UNPACKDIR}/epycd8-lab ${D}${libexecdir}/epycd8-lab
    install -D -m 0644 ${UNPACKDIR}/epycd8-lab.service ${D}${systemd_system_unitdir}/epycd8-lab.service
    sed -i 's|@LIBEXECDIR@|${libexecdir}|g' ${D}${systemd_system_unitdir}/epycd8-lab.service
}
