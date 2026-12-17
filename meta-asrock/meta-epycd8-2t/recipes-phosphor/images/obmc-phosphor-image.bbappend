# Reserve space for Redfish, KVM, sensor, fan and power packages. Keep
# management software in the image budget even while its outputs are masked.
IMAGE_FEATURES:remove:epycd8-2t = " \
    obmc-chassis-mgmt obmc-chassis-state-mgmt obmc-console obmc-debug-collector \
    obmc-devtools obmc-dmtf-pmci obmc-dmtf-spdm obmc-fan-control obmc-fan-mgmt \
    obmc-flash-mgmt obmc-health-monitor obmc-host-ctl obmc-host-ipmi obmc-leds \
    obmc-net-ipmi obmc-remote-logging-mgmt obmc-software obmc-system-mgmt \
    obmc-telemetry obmc-tpm obmc-user-mgmt-ldap obmc-webui ssh-server-dropbear \
"
# Select the PID controller directly to avoid pulling in a second fan stack.
IMAGE_INSTALL:append:epycd8-2t = " phosphor-pid-control epycd8-lab"

# No firmware update archive and no use of the public development signing key.
IMAGE_FSTYPES:remove:epycd8-2t = "mtd-static-tar mtd-static-alltar"

# Run after package installation. A mask installed by a package can cause
# another package's systemctl enable to fail, depending on install order.
ROOTFS_POSTPROCESS_COMMAND:append:epycd8-2t = " epycd8_mask_backends"

epycd8_mask_backends() {
    units="${IMAGE_ROOTFS}${sysconfdir}/systemd/system"
    install -d "$units"
    for unit in phosphor-pid-control.service obmc-ikvm.service \
        xyz.openbmc_project.Chassis.Control.Power@.service \
        xyz.openbmc_project.Chassis.Control.Power@0.service \
        chassis-system-reset.service bmcweb.socket bmcweb.service; do
        # Power@0 also has a direct sysinit.target.wants symlink.
        ln -sfn /dev/null "$units/$unit"
        [ "$(readlink "$units/$unit")" = /dev/null ] || bbfatal "Failed to mask $unit"
    done
}
