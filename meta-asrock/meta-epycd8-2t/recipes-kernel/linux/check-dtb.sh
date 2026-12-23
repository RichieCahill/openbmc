#!/usr/bin/env bash
# Check compiled artifacts independently of the BitBake work directory.
set -euo pipefail
network=0
full=0
panel=0
board=0
hardware=0
case ${1-} in
    --network) network=1; shift ;;
    --full) network=1; full=1; shift ;;
    --board) network=1; full=1; panel=1; board=1; shift ;;
    --hardware) network=1; full=1; panel=1; board=1; hardware=1; shift ;;
    --panel) network=1; full=1; panel=1; shift ;;
esac
if (( $# < 1 || $# > 2 )); then
    echo "Usage: $0 [--network|--full|--panel|--board|--hardware] aspeed-bmc-asrock-epycd8-2t.dtb [kernel.config]" >&2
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

if (( hardware )); then
    expect s / model 'ASRock Rack EPYCD8-2T BMC'
    expect s / compatible 'asrock,epycd8-2t-bmc aspeed,ast2500'
else
    expect s / model 'ASRock EPYCD8-2T BMC (QEMU only)'
    expect s / compatible 'asrock,epycd8-2t-bmc-qemu aspeed,ast2500'
fi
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
# SD2 shares D0..D3 with the power and reset button pairs.
expect s /ahb/apb/sd-controller@1e740000/sdhci@200 status disabled
if (( network )); then
    expect s "$mac0" status okay
    expect s "$mac0" phy-mode rgmii
    fdtget -p "$dtb" "$mac0" | grep -Fxq asrock,preserve-rtl8211e-delays || {
        echo 'Missing RTL8211E strap timing policy' >&2
        exit 1
    }
    expect s "$mac0" pinctrl-names default
    pins=/ahb/apb/syscon@1e6e2000/pinctrl
    rgmii=$(fdtget -t x "$dtb" "$pins/rgmii1_default" phandle)
    mdio=$(fdtget -t x "$dtb" "$pins/mdio1_default" phandle)
    expect x "$mac0" pinctrl-0 "$rgmii $mdio"
    if fdtget -p "$dtb" "$mac0" | grep -Exq 'use-ncsi|phy-handle|fixed-link|phy|phy-device' ||
        fdtget -l "$dtb" "$mac0" | grep -Eq '^(mdio|fixed-link)(@.*)?$'; then
        echo 'Expected dedicated Ethernet with automatic MDIO discovery' >&2
        exit 1
    fi
else
    expect s "$mac0" status disabled
fi
for device in "$fmc"/flash@{1,2} /ahb/spi@{1e630000,1e631000} \
        /ahb/ethernet@1e680000 /ahb/apb/{sgpio@1e780200,display@1e6e6000}; do
    expect s "$device" status disabled
done

lpc=/ahb/apb/lpc@1e789000
for dev in kcs@24 kcs@28 kcs@114 ibt@140; do
    expect s "$lpc/$dev" status disabled
done
if (( board )); then
    expect s "$lpc/kcs@2c" status okay
    expect x "$lpc/kcs@2c" aspeed,lpc-io-reg ca2
    if fdtget -p "$dtb" "$lpc/kcs@2c" | grep -qx aspeed,lpc-interrupts; then
        echo 'Expected polled host KCS without a host IRQ' >&2
        exit 1
    fi
else
    expect s "$lpc/kcs@2c" status disabled
fi

gpio=/ahb/apb/gpio@1e780000
pwm=/ahb/apb/pwm-tacho-controller@1e786000
adc=/ahb/apb/adc@1e6e9000
video=/ahb/apb/video@1e700000
vhub=/ahb/usb-vhub@1e6a0000
status=disabled
if (( full )); then
    status=okay
fi
for device in "$gpio" "$pwm" "$adc" "$video" "$vhub"; do
    expect s "$device" status "$status"
done
if (( full )); then
    # No raw GPIO hogs or line names for the host buttons.
    if [[ -n $(fdtget -l "$dtb" "$gpio") ]] || fdtget -p "$dtb" "$gpio" | grep -qx gpio-line-names; then
        echo 'Unexpected GPIO hogs or named physical lines' >&2
        exit 1
    fi
    pin_id=$(fdtget -t u "$dtb" "$pins" phandle)
    if (( panel )); then
        if fdtget -p "$dtb" /gpio-sim &>/dev/null; then
            echo 'Unexpected simulated GPIO bank in panel build' >&2
            exit 1
        fi
        gp=$(fdtget -t u "$dtb" "$gpio" phandle)
        expect u "$gpio" gpio-ranges "$pin_id 0 0 24 $pin_id 28 28 204"
        expect s /epycd8-panel compatible asrock,epycd8-panel
        expect u /epycd8-panel aspeed,scu "$(fdtget -t u "$dtb" /ahb/apb/syscon@1e6e2000 phandle)"
        expect u /epycd8-panel panel-gpios "$gp 24 1 $gp 25 1 $gp 26 1 $gp 27 1"
        expect u /epycd8-panel power-good-gpios "$gp 217 0"
        expect s /epycd8-panel pinctrl-names buttons
        button_pins=()
        for i in 0 2; do
            group="$pins/gpid${i}_default"
            expect s "$group" function "GPID$i"
            expect s "$group" groups "GPID$i"
            button_pins+=("$(fdtget -t x "$dtb" "$group" phandle)")
        done
        expect x /epycd8-panel pinctrl-0 "${button_pins[*]}"
    else
        if fdtget -p "$dtb" /epycd8-panel &>/dev/null; then
            echo 'Unexpected panel controller in gpio-sim build' >&2
            exit 1
        fi
        expect u "$gpio" gpio-ranges "$pin_id 0 0 232"
        expect s /gpio-sim compatible gpio-simulator
        expect s /gpio-sim/bank0 gpio-sim,label epycd8-host-sim
        expect u /gpio-sim/bank0 ngpios 6
        expect s /gpio-sim/bank0 gpio-line-names \
            'SIM_PSU_GOOD SIM_POWER_OUT SIM_RESET_OUT SIM_POST_COMPLETE SIM_POWER_BUTTON SIM_RESET_BUTTON'
    fi

    [[ $(fdtget -l "$dtb" "$pwm" | wc -l) -eq 4 ]] || { echo 'Expected four PWM outputs' >&2; exit 1; }
    pwm_pins=()
    for i in {0..3}; do
        pwm_pins+=("$(fdtget -t x "$dtb" "$pins/pwm${i}_default" phandle)")
        expect u "$pwm/fan@$i" reg "$i"
        expect bu "$pwm/fan@$i" aspeed,fan-tach-ch "$i $((i + 8))"
    done
    expect x "$pwm" pinctrl-0 "${pwm_pins[*]}"

    adc_pins=()
    channels=()
    adc_handle=$(fdtget -t u "$dtb" "$adc" phandle)
    for i in {0..5} {11..14}; do
        adc_pins+=("$(fdtget -t x "$dtb" "$pins/adc${i}_default" phandle)")
        channels+=("$adc_handle" "$i")
    done
    expect x "$adc" pinctrl-0 "${adc_pins[*]}"
    expect s /iio-hwmon compatible iio-hwmon
    expect u /iio-hwmon io-channels "${channels[*]}"

    pool=/reserved-memory/jpegbuffer
    expect s "$pool" compatible shared-dma-pool
    expect x "$pool" size 2800000
    expect x "$video" memory-region "$(fdtget -t x "$dtb" "$pool" phandle)"
    expect x "$vhub" pinctrl-0 "$(fdtget -t x "$dtb" "$pins/usb2ad_default" phandle)"
fi

sensor_bus=/ahb/apb/bus@1e78a000/i2c@300
expect s /aliases i2c7 "$sensor_bus"
for i in {0..13}; do
    bus=$(fdtget -t s "$dtb" /aliases "i2c$i")
    if (( i == 7 )); then
        expect s "$bus" status okay
        expected=temperature-sensor@4d
        if (( hardware )); then expected=''; fi
        [[ $(fdtget -l "$dtb" "$bus") == "$expected" ]] || {
            echo 'Unexpected I2C7 devices' >&2
            exit 1
        }
    elif (( full && i == 1 )); then
        expect s "$bus" status okay
        [[ $(fdtget -l "$dtb" "$bus") == hwmon@2d ]] || { echo 'Unexpected I2C1 devices' >&2; exit 1; }
        expect s "$bus/hwmon@2d" compatible nuvoton,nct6779
        expect x "$bus/hwmon@2d" reg 2d
        expect u "$bus/hwmon@2d" nuvoton,tsi-channel-mask 1
        if (( board )); then
            expect x "$bus/hwmon@2d" asrock,epycd8-temperatures ""
        fi
    elif (( full && i == 2 )); then
        expect s "$bus" status okay
        [[ -z $(fdtget -l "$dtb" "$bus") ]] || { echo 'Unexpected I2C2 devices' >&2; exit 1; }
    else
        expect s "$bus" status disabled
    fi
done
if (( ! hardware )); then
    expect s "$sensor_bus/temperature-sensor@4d" compatible national,lm75a
    expect x "$sensor_bus/temperature-sensor@4d" reg 4d
fi

if (( $# == 2 )); then
    required=(MACH_ASPEED_G5 SERIAL_8250_CONSOLE MTD_OF_PARTS MTD_SPI_NOR
              SPI_ASPEED_SMC SQUASHFS JFFS2_FS RD_XZ I2C_ASPEED HWMON SENSORS_LM75 IO_URING)
    forbidden='DEVMEM|DRM'
    if (( network )); then
        required+=(FTGMAC100 PHYLIB MDIO_BUS REALTEK_PHY)
    fi
    if (( full )); then
        required+=(GPIO_ASPEED GPIO_CDEV GPIO_CDEV_V1 GPIO_SIM CONFIGFS_FS
                   IPMI_KCS_BMC ASPEED_KCS_IPMI_BMC IPMI_KCS_BMC_CDEV_IPMI
                   SENSORS_ASPEED IIO ASPEED_ADC SENSORS_IIO_HWMON I2C_CHARDEV
                   I2C_MUX I2C_MUX_PCA954x SENSORS_NCT6775_I2C SENSORS_JC42
                   SENSORS_W83773G CMA DMA_CMA MEDIA_SUPPORT VIDEO_DEV VIDEO_ASPEED
                   USB_GADGET USB_ASPEED_VHUB USB_CONFIGFS USB_CONFIGFS_F_HID)
    else
        forbidden+='|MEDIA_SUPPORT|USB_GADGET|SENSORS_ASPEED'
    fi
    for option in "${required[@]}"; do
        grep -Fqx "CONFIG_${option}=y" "$2" || {
            echo "Expected built-in CONFIG_${option}" >&2
            exit 1
        }
    done
    if grep -E "^CONFIG_($forbidden)=[ym]$" "$2"; then
        echo 'Unexpected physical interface driver in this lab configuration' >&2
        exit 1
    fi
fi
echo 'EPYCD8-2T artifact checks passed'
