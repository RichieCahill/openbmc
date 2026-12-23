SUMMARY = "EPYCD8 independent thermal supervisor and cooling readiness"
LICENSE = "MIT"
LIC_FILES_CHKSUM = "file://${COMMON_LICENSE_DIR}/MIT;md5=0835ade698e0bcf8506ecda2f7b4f302"
COMPATIBLE_MACHINE = "^epycd8-2t$"
PACKAGE_ARCH = "${MACHINE_ARCH}"
DEPENDS = "systemd"
SRC_URI = "file://epycd8-thermal.c file://epycd8-thermal.service"
S = "${UNPACKDIR}"

inherit systemd
SYSTEMD_SERVICE:${PN} = "epycd8-thermal.service"

do_compile() {
    ${CC} ${CPPFLAGS} ${CFLAGS} "${S}/epycd8-thermal.c" \
        -o "${B}/epycd8-thermal" ${LDFLAGS} -lsystemd
}

do_install() {
    install -D -m 0755 "${B}/epycd8-thermal" "${D}${bindir}/epycd8-thermal"
    install -D -m 0644 "${S}/epycd8-thermal.service" \
        "${D}${systemd_system_unitdir}/epycd8-thermal.service"
    sed -i 's|@BINDIR@|${bindir}|g' "${D}${systemd_system_unitdir}/epycd8-thermal.service"
}
