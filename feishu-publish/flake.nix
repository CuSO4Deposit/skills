{
  description = "Python runtime for feishu-publish";

  inputs.nixpkgs.url = "github:NixOS/nixpkgs/nixos-unstable";

  outputs =
    { nixpkgs, ... }:
    {
      packages = nixpkgs.lib.genAttrs nixpkgs.lib.systems.flakeExposed (
        system:
        let
          pkgs = nixpkgs.legacyPackages.${system};
        in
        {
          python = pkgs.python3.withPackages (ps: [
            ps.markdown-it-py
            ps.ruamel-yaml
          ]);
        }
      );
    };
}
