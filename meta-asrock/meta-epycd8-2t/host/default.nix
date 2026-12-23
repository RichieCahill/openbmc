# SPDX-License-Identifier: MIT
{ pkgs ? import <nixpkgs> { } }:
let
  inherit (import ./service.nix { inherit pkgs; }) properties command;
  exec = pkgs.lib.escapeShellArgs command;
  options = pkgs.lib.escapeShellArgs (
    pkgs.lib.mapAttrsToList (key: value: "--property=${key}=${value}") properties
  );
in
pkgs.linkFarm "jeeves-thermal" [
  {
    name = "bin/check-jeeves-thermal";
    path = pkgs.writeShellScript "check-jeeves-thermal" ''
      exec ${exec} --check
    '';
  }
  {
    name = "bin/start-jeeves-thermal";
    path = pkgs.writeShellScript "start-jeeves-thermal" ''
      set -eu
      ${exec} --check
      exec /run/current-system/sw/bin/systemd-run --no-ask-password \
        --unit=jeeves-thermal.service --service-type=notify \
        ${options} ${exec} --guard
    '';
  }
]
