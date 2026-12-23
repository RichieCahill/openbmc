# SPDX-License-Identifier: MIT
{ config, lib, pkgs, ... }:
let
  inherit (import ./service.nix { inherit pkgs; }) properties command;
in
{
  options.services.jeeves-thermal.enable =
    lib.mkEnableOption "independent EPYCD8 monitoring with graceful thermal shutdown";
  config = lib.mkIf config.services.jeeves-thermal.enable {
    boot.kernelModules = [ "k10temp" ];
    systemd.services.jeeves-thermal = {
      description = "Monitor Jeeves CPU temperatures independently of the BMC";
      wantedBy = [ "multi-user.target" ];
      after = [ "systemd-modules-load.service" ];
      serviceConfig = properties // {
        Type = "notify";
        ExecStart = lib.escapeShellArgs (command ++ [ "--guard" ]);
      };
    };
  };
}
