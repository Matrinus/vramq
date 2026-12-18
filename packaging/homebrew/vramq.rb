# Skeleton for the future homebrew-vramq tap. No tap exists yet; this file is
# not audited and is not installed by anything. Keep it in sync with the sdist
# that CI attaches to the GitHub Release.
class Vramq < Formula
  include Language::Python::Virtualenv

  desc "Serialise GPU jobs by VRAM budget, one queue per GPU card"
  homepage "https://github.com/Matrinus/vramq"
  url "https://github.com/Matrinus/vramq/releases/download/v0.2.0/vramq-0.2.0.tar.gz"
  # sha256 of the CI-built v0.2.0 sdist, copied from the release notes
  # (sdist builds are not byte-reproducible; never use a local build here).
  sha256 "c22ec544224ab4b23da4f6465e1f83da4be26485107d27d24edc5fc640561449"
  license "MIT"

  depends_on "python@3.12"

  def install
    virtualenv_create(libexec, "python3.12")
    system libexec/"bin/python", "-m", "pip", "install", "--no-deps", "."
    bin.install_symlink libexec/"bin/vramq"
  end

  test do
    assert_match "vramq 0.2.0", shell_output("#{bin}/vramq --version")
  end
end
