FILESEXTRAPATHS:prepend := "${THISDIR}/${BPN}:"
SRC_URI:append:epycd8-2t = " file://epycd8-2t-qemu.json"
PACKAGE_ARCH:epycd8-2t = "${MACHINE_ARCH}"

# No FRU EEPROM scanning, GPIO presence daemon, or device-tree VPD parser.
PACKAGECONFIG:epycd8-2t = ""

do_install:append:epycd8-2t() {
    # The build installs hundreds of unrelated chassis configurations by
    # default. Keep only the one unconditional QEMU record, plus the schemas.
    confdir="${D}${datadir}/${BPN}/configurations"
    rm -rf "$confdir"
    install -D -m 0644 "${UNPACKDIR}/epycd8-2t-qemu.json" "$confdir/epycd8-2t-qemu.json"
}
