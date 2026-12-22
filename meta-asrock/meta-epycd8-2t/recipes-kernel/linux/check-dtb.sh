#!/usr/bin/env bash
# Check compiled artifacts independently of the BitBake work directory.
set -euo pipefail
network=0
if [[ ${1-} == --network ]]; then
    network=1
    shift
fi
if (( $# < 1 || $# > 2 )); then
    echo "Usage: $0 [--network] aspeed-bmc-asrock-epycd8-2t.dtb [kernel.config]" >&2
    exit 2
fi
dtb=$1

expect() {
    local observed
    observed=$(fdtget -t "$1" "$dtb" "$2" "$3")
    if [[ "$observed" != "$4" ]]; then
        printf '%s %s expected %s, found %s\n' "$2" "$3" "$4" "$observed" >&2
        exit 1
    fi
}

expect s / model 'ASRock EPYCD8-2T BMC (QEMU only)'
expect s / compatible 'asrock,epycd8-2t-bmc-qemu aspeed,ast2500'
expect x /memory@80000000 reg '80000000 10000000'
expect s /chosen bootargs 'console=ttyS4,115200 earlycon'
uart=/ahb/apb/serial@1e784000
expect s /chosen stdout-path "$uart"
expect s /aliases serial4 "$uart"
expect s "$uart" status okay

fmc=/ahb/spi@1e620000
expect s "$fmc" status okay
expect s "$fmc/flash@0" status okay
expect s "$fmc/flash@0" label bmc
parts="$fmc/flash@0/partitions"
expect s "$parts" compatible fixed-partitions
[[ $(fdtget -l "$dtb" "$parts" | wc -l) -eq 5 ]] || { echo 'Expected five partitions' >&2; exit 1; }
while read -r label address length; do
    part="$parts/$label@$address"
    expect s "$part" label "$label"
    expect x "$part" reg "$address $length"
done <<'PARTITIONS'
u-boot 0 60000
u-boot-env 60000 20000
kernel 80000 440000
rofs 4c0000 1740000
rwfs 1c00000 400000
PARTITIONS

mac0=/ahb/ethernet@1e660000
if (( network )); then
    expect s "$mac0" status okay
    expect s "$mac0" pinctrl-names default
    pins=/ahb/apb/syscon@1e6e2000/pinctrl
    rgmii=$(fdtget -t x "$dtb" "$pins/rgmii1_default" phandle)
    mdio=$(fdtget -t x "$dtb" "$pins/mdio1_default" phandle)
    expect x "$mac0" pinctrl-0 "$rgmii $mdio"
else
    expect s "$mac0" status disabled
fi
for device in "$fmc"/flash@{1,2} /ahb/spi@{1e630000,1e631000} \
        /ahb/ethernet@1e680000 /ahb/usb-vhub@1e6a0000 \
        /ahb/apb/{gpio@1e780000,sgpio@1e780200,pwm-tacho-controller@1e786000} \
        /ahb/apb/{adc@1e6e9000,video@1e700000,display@1e6e6000}; do
    expect s "$device" status disabled
done

sensor_bus=/ahb/apb/bus@1e78a000/i2c@300
expect s /aliases i2c7 "$sensor_bus"
for i in {0..13}; do
    bus=$(fdtget -t s "$dtb" /aliases "i2c$i")
    if (( i == 7 )); then
        expect s "$bus" status okay
        [[ $(fdtget -l "$dtb" "$bus") == temperature-sensor@4d ]] || {
            echo 'Unexpected I2C7 devices' >&2
            exit 1
        }
    else
        expect s "$bus" status disabled
    fi
done
expect s "$sensor_bus/temperature-sensor@4d" compatible national,lm75a
expect x "$sensor_bus/temperature-sensor@4d" reg 4d

if (( $# == 2 )); then
    if (( network )); then
        grep -Fqx CONFIG_FTGMAC100=y "$2"
    fi
    for option in MACH_ASPEED_G5 SERIAL_8250_CONSOLE MTD_OF_PARTS MTD_SPI_NOR \
                  SPI_ASPEED_SMC SQUASHFS JFFS2_FS RD_XZ I2C_ASPEED HWMON SENSORS_LM75 IO_URING; do
        grep -Fqx "CONFIG_${option}=y" "$2" || {
            echo "Expected built-in CONFIG_${option}" >&2
            exit 1
        }
    done
    if grep -E '^CONFIG_(DEVMEM|DRM|MEDIA_SUPPORT|USB_GADGET|SENSORS_ASPEED)=[ym]$' "$2"; then
        echo 'Unexpected physical interface driver in this lab configuration' >&2
        exit 1
    fi
fi
echo 'EPYCD8-2T QEMU artifact checks passed'
