{
  description = "Publish Markdown to Feishu";

  inputs.nixpkgs.url = "github:NixOS/nixpkgs/nixos-unstable";

  outputs =
    { nixpkgs, ... }:
    {
      packages = nixpkgs.lib.genAttrs nixpkgs.lib.systems.flakeExposed (
        system: import ./. { pkgs = nixpkgs.legacyPackages.${system}; }
      );
    };
}
