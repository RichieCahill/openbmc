# Rebuild the embedded trust anchor if a key changes at the same path.
python __anonymous() {
    if d.getVar('MACHINE') == 'epycd8-2t' and d.getVar('EPYCD8_NETWORK') == '1':
        d.appendVarFlag('do_install', 'file-checksums', ' %s:True' % d.getVar('SIGNING_KEY'))
}

do_install:append:epycd8-2t() {
    if [ "${EPYCD8_NETWORK}" = 1 ]; then
        public="${UNPACKDIR}/publickey"
        openssl rsa -pubin -in "$public" -noout || bbfatal "Use an RSA signing key"
        # SHA-256 of the PEM public half of meta-phosphor's OpenBMC.priv.
        # Also refuse copies of that key under another filename.
        case "$(sha256sum "$public")" in
            717f216fdbded959de2c6d017e0a9e2b9e644a982be2c8e01c43ad041297903b*)
                bbfatal "The published OpenBMC development key cannot sign network lab images" ;;
        esac
    fi
}
