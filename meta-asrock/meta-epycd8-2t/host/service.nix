# SPDX-License-Identifier: MIT
# Shared by the NixOS unit and the optional transient trial.
{ pkgs }:
{
  command = [
    "${pkgs.python3}/bin/python3"
    "-I"
    "-B"
    "-u"
    "${./jeeves_thermal.py}"
  ];
  properties = {
    WatchdogSec = "10s";
    TimeoutStartSec = "15s";
    Restart = "always";
    RestartSec = "2s";
    NoNewPrivileges = "yes";
    ProtectSystem = "strict";
    ProtectHome = "yes";
    ProtectKernelTunables = "yes";
    PrivateDevices = "yes";
    PrivateTmp = "yes";
    RestrictAddressFamilies = "AF_UNIX";
  };
}
