# Preserve the per-instance HTTPS identity alongside the existing user database.
do_install:append:epycd8-2t() {
    if [ "${EPYCD8_NETWORK}" = 1 ]; then
        echo /etc/ssl/certs/https/server.pem >> "${D}/whitelist"
        # Only shutdown consumes the updater's atomically staged directory.
        # Keep the original init-time path for reset and recovery operations.
        for script in shutdown update; do
            grep -qx 'image=/run/initramfs/image-' "${D}/$script" || bbfatal "Unexpected image path in $script"
            sed -i '/^image=\/run\/initramfs\/image-$/a if test -d /run/initramfs/pending; then image=/run/initramfs/pending/image-; fi' "${D}/$script"
        done
    fi
}
