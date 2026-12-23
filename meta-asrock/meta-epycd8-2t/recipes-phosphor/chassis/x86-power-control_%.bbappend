FILESEXTRAPATHS:prepend := "${THISDIR}/${BPN}:"
EPYCD8_POWER_FILES = " \
    file://power-config-host0.json \
    file://epycd8-qemu-host.c \
    file://epycd8-qemu-host.service \
    file://10-epycd8-qemu-host.conf \
"
DEPENDS:append:epycd8-2t = "${@' phosphor-dbus-interfaces' if d.getVar('EPYCD8_PANEL') == '1' else ''}"
EPYCD8_PANEL_FILES = " \
    file://0001-Use-the-EPYCD8-panel-controller.patch \
    file://epycd8-panel.hpp \
    file://power-config-panel.json \
"
SRC_URI:append:epycd8-2t = "${@d.getVar('EPYCD8_PANEL_FILES' if d.getVar('EPYCD8_PANEL') == '1' else 'EPYCD8_POWER_FILES') if d.getVar('EPYCD8_FULL') == '1' else ''}"
SRC_URI:append:epycd8-2t = "${@' file://0002-Require-cooling-before-cycling.patch' if d.getVar('EPYCD8_HARDWARE') == '1' else ''}"
PACKAGE_ARCH:epycd8-2t = "${MACHINE_ARCH}"

do_configure:prepend:epycd8-2t() {
    if [ "${EPYCD8_PANEL}" = 1 ] && [ "${EPYCD8_FULL}" = 1 ]; then
        install -m 0644 "${UNPACKDIR}/epycd8-panel.hpp" "${S}/src/epycd8-panel.hpp"
    elif [ "${EPYCD8_FULL}" = 1 ]; then
        install -m 0644 "${UNPACKDIR}/epycd8-qemu-host.c" "${S}/epycd8-qemu-host.c"
    fi
}

do_compile:append:epycd8-2t() {
    if [ "${EPYCD8_FULL}" = 1 ] && [ "${EPYCD8_PANEL}" != 1 ]; then
        ${CC} ${CPPFLAGS} ${CFLAGS} "${S}/epycd8-qemu-host.c" \
            -o "${B}/epycd8-qemu-host" ${LDFLAGS} -lsystemd
    fi
}

do_install:append:epycd8-2t() {
    if [ "${EPYCD8_PANEL}" = 1 ] && [ "${EPYCD8_FULL}" = 1 ]; then
        install -m 0644 "${UNPACKDIR}/power-config-panel.json" \
            "${D}${datadir}/${BPN}/power-config-host0.json"
    elif [ "${EPYCD8_FULL}" = 1 ]; then
        install -m 0644 "${UNPACKDIR}/power-config-host0.json" \
            "${D}${datadir}/${BPN}/power-config-host0.json"
        install -m 0755 "${B}/epycd8-qemu-host" "${D}${bindir}/"
        install -m 0644 "${UNPACKDIR}/epycd8-qemu-host.service" "${D}${systemd_system_unitdir}/"
        install -D -m 0644 "${UNPACKDIR}/10-epycd8-qemu-host.conf" \
            "${D}${systemd_system_unitdir}/xyz.openbmc_project.Chassis.Control.Power@.service.d/10-epycd8-qemu-host.conf"
    fi
}

FILES:${PN}:append:epycd8-2t = " \
    ${systemd_system_unitdir}/epycd8-qemu-host.service \
    ${systemd_system_unitdir}/xyz.openbmc_project.Chassis.Control.Power@.service.d \
"
