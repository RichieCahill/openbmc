# The only live sensor in this machine is a DT-bound virtual temperature
# input. Omit the remaining daemons, especially fan and PWM management.
PACKAGECONFIG:epycd8-2t = "hwmontempsensor"
