"""Check EPYCD8 board cooling and hardware watchdog setup in a private AST2500 VM."""

import pincheck


def verify(work, stream):
    """Read only the latest boot and current emulated peripheral registers."""
    log = (work / 'serial.log').read_bytes()
    if b'U-Boot 20' not in log:
        raise RuntimeError('Missing U-Boot banner for cooling checks')
    current = log.rsplit(b'U-Boot 20', 1)[-1]
    before, boundary, after = current.partition(b'Starting kernel')
    if not boundary or b'EPYCD8_COOLING early PWM unconfirmed' not in before:
        raise RuntimeError('Missing early fan readback diagnostic on this QEMU boot')
    if (b'EPYCD8_COOLING PWM0-3 register guard active' not in after or
            after.count(b'EPYCD8_COOLING PWM readback unavailable') != 1 or
            b'EPYCD8_COOLING PWM register readback recovered' in after):
        raise RuntimeError('Expected a running guard reporting the missing PWM model once')
    if b'Watchdog running with a hardware timeout of 2min' not in after:
        raise RuntimeError('Missing systemd watchdog startup')

    # Aspeed G5 SCU reset and pinctrl values for PWM0..3 (N0..3).
    def read(address):
        return pincheck.read32(stream, address)

    if (read(0x1e6e2004) & (1 << 9) or read(0x1e6e2088) & 15 != 15 or
            read(0x1e6e2090) & (1 << 5) or read(0x1e6e2094) & 3):
        raise RuntimeError('PWM peripheral is in reset or pads are claimed by another function')
    # WDT1 CTRL selects 1 MHz, reset output to BMC SoC only and enable.
    # Check the actual reload value, independent of systemd's log.
    reload_ticks = read(0x1e785004)
    control = read(0x1e78500c)
    if control & 0xff != 0x13 or reload_ticks != 120_000_000:
        raise RuntimeError('Unexpected AST2500 watchdog reset mode, enable or timeout')
    return {'early_request_confirmed': False, 'pwm0_to_3_mux_selected': True,
            'kernel_register_guard': True, 'pwm_readback_available': False,
            'watchdog_control': control, 'watchdog_timeout_seconds': reload_ticks // 1_000_000,
            'watchdog_expiry_tested': False, 'physical_cooling_tested': False}
