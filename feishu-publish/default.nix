{ pkgs }:
let
  python = pkgs.python3.withPackages (ps: [
    ps.markdown-it-py
    ps.ruamel-yaml
  ]);
in
{
  inherit python;
  default = pkgs.writeShellScriptBin "publish-to-feishu" ''
    export PATH="$PATH:${pkgs.lib.makeBinPath [ pkgs.lark-cli ]}"
    exec ${python}/bin/python3 -B ${./scripts}/publish.py "$@"
  '';
}
