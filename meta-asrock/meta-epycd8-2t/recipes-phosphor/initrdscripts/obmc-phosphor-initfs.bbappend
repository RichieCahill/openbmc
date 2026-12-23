FILESEXTRAPATHS:prepend:epycd8-2t := "${THISDIR}/${BPN}:"
SRC_URI:append:epycd8-2t = "${@' file://0001-Skip-unchanged-EPYCD8-partitions.patch' if d.getVar('EPYCD8_NETWORK') == '1' else ''}"
SRC_URI:append:epycd8-2t = "${@' file://0002-Interlock-EPYCD8-hardware-flash.patch' if d.getVar('EPYCD8_HARDWARE') == '1' else ''}"

# Preserve the per-instance HTTPS identity alongside the existing user database.
do_install:append:epycd8-2t() {
    if [ "${EPYCD8_NETWORK}" = 1 ]; then
        echo /etc/ssl/certs/https/server.pem >> "${D}/whitelist"
        if [ "${EPYCD8_BOARD}" = 1 ]; then
            # The stock whitelist already preserves /etc/ipmi_pass.
            echo /etc/key_file >> "${D}/whitelist"
            echo /var/lib/ipmi >> "${D}/whitelist"
        fi
        # Only shutdown consumes the updater's atomically staged directory.
        # Keep the original init-time path for reset and recovery operations.
        for script in shutdown update; do
            grep -qx 'image=/run/initramfs/image-' "${D}/$script" || bbfatal "Unexpected image path in $script"
            sed -i '/^image=\/run\/initramfs\/image-$/a if test -d /run/initramfs/pending; then image=/run/initramfs/pending/image-; fi' "${D}/$script"
        done
    fi
}
