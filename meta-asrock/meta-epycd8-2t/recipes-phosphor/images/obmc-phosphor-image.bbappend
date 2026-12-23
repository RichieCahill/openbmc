# Use x86-power-control from obmc-host-state-mgmt for both host and chassis.
# Select fan control and the signed static updater directly below.
IMAGE_FEATURES:remove:epycd8-2t = " \
    obmc-chassis-mgmt obmc-chassis-state-mgmt obmc-console obmc-debug-collector \
    obmc-devtools obmc-dmtf-pmci obmc-dmtf-spdm obmc-fan-control obmc-fan-mgmt \
    obmc-flash-mgmt obmc-health-monitor obmc-host-ctl obmc-host-ipmi obmc-leds \
    obmc-net-ipmi obmc-remote-logging-mgmt obmc-software obmc-system-mgmt \
    obmc-telemetry obmc-tpm obmc-user-mgmt-ldap ssh-server-dropbear \
    ${@'obmc-webui' if d.getVar('EPYCD8_FULL') != '1' else ''} \
"
# Select the PID controller directly to avoid pulling in a second fan stack.
IMAGE_INSTALL:append:epycd8-2t = " phosphor-pid-control epycd8-lab"

# The BMC updater accepts the signed partition tar. The raw 32 MiB image
# exceeds bmcweb's transfer limit and is never an update payload here.
IMAGE_FSTYPES:remove:epycd8-2t = "mtd-static-alltar ${@'mtd-static-tar' if d.getVar('EPYCD8_NETWORK') != '1' else ''}"
IMAGE_INSTALL:append:epycd8-2t = "${@' phosphor-software-manager-updater phosphor-software-manager-version' if d.getVar('EPYCD8_NETWORK') == '1' else ''}"

# Provision a password only in the private, writable overlay. Never ship
# a shared login in the network-enabled factory image or the update.
EPYCD8_USERS = "usermod -p '!' root; useradd -M -s /sbin/nologin -G priv-admin,redfish,web labadmin;"
EXTRA_USERS_PARAMS:append:epycd8-2t = "${@' ' + d.getVar('EPYCD8_USERS') if d.getVar('EPYCD8_NETWORK') == '1' else ''}"

python __anonymous() {
    if (d.getVar("MACHINE") == "epycd8-2t" and d.getVar("EPYCD8_PANEL") == "1"
            and d.getVar("EPYCD8_FULL") != "1"):
        bb.fatal("EPYCD8_PANEL requires EPYCD8_FULL")
    if (d.getVar('MACHINE') == 'epycd8-2t' and d.getVar('EPYCD8_FULL') == '1'
            and d.getVar('EPYCD8_NETWORK') != '1'):
        bb.fatal('EPYCD8_FULL requires EPYCD8_NETWORK for login and updates')
    if d.getVar('MACHINE') == 'epycd8-2t' and d.getVar('EPYCD8_NETWORK') == '1':
        key = d.getVar('SIGNING_KEY') or ''
        if (d.getVar('INSECURE_KEY') == 'True' or d.getVar('SIGNING_PUBLIC_KEY')
                or not os.path.isabs(key) or not os.path.isfile(key)):
            bb.fatal('The EPYCD8 network lab requires an explicit private SIGNING_KEY file')
        d.appendVarFlag('do_generate_static_tar', 'file-checksums', ' %s:True' % key)
}

# Run after package installation. A mask installed by a package can cause
# another package's systemctl enable to fail, depending on install order.
ROOTFS_POSTPROCESS_COMMAND:append:epycd8-2t = "${@' epycd8_mask_backends' if d.getVar('EPYCD8_FULL') != '1' else ''}"

epycd8_mask_backends() {
    units="${IMAGE_ROOTFS}${sysconfdir}/systemd/system"
    install -d "$units"
    for unit in phosphor-pid-control.service obmc-ikvm.service \
        xyz.openbmc_project.Chassis.Control.Power@.service \
        xyz.openbmc_project.Chassis.Control.Power@0.service \
        chassis-system-reset.service bmcweb.socket bmcweb.service; do
        case "$unit" in
            bmcweb.*) [ "${EPYCD8_NETWORK}" != 1 ] || continue ;;
        esac
        # Power@0 also has a direct sysinit.target.wants symlink.
        ln -sfn /dev/null "$units/$unit"
        [ "$(readlink "$units/$unit")" = /dev/null ] || bbfatal "Failed to mask $unit"
    done
}

# The image class includes this field in the signed split-tar MANIFEST.
OBMC_COMPATIBLE_NAMES:epycd8-2t = "${@d.getVar('EPYCD8_UPDATE_PROFILE') if d.getVar('EPYCD8_NETWORK') == '1' else ''}"
