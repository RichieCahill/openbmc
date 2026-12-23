# The update MANIFEST and running SquashFS both derive their version from
# this recipe. Reject invalid hardware versions before producing either.
python do_compile:prepend:epycd8-2t() {
    import re
    if d.getVar("EPYCD8_HARDWARE") == "1":
        fields = (d.getVar("VERSION_ID") or "").split(".")
        if len(fields) != 3 or any(
            not re.fullmatch(r"0|[1-9][0-9]{0,9}", field) or int(field) > 4294967295
            for field in fields
        ):
            bb.fatal("EPYCD8 hardware requires VERSION_ID:pn-os-release as a canonical unsigned major.minor.patch")
}
