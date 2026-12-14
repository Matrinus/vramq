# Skeleton for the future homebrew-vramq tap. No tap exists yet; this file is
# not audited and is not installed by anything. Keep it in sync with the sdist
# that CI attaches to the GitHub Release.
class Vramq < Formula
  include Language::Python::Virtualenv

  desc "Serialise GPU jobs by VRAM budget on a single card"
  homepage "https://github.com/Matrinus/vramq"
  url "https://github.com/Matrinus/vramq/releases/download/v0.1.0/vramq-0.1.0.tar.gz"
  # sdist builds are not byte-reproducible, so a hash computed locally does not
  # match the asset CI builds. The release notes print the authoritative
  # sha256sum of every asset; paste it here before the tap goes live.
  sha256 "742986e051376e35adcec6f4cf10d340cab2a8fa137711227cfabae22e68c0c4"
  license "MIT"

  depends_on "python@3.12"

  def install
    virtualenv_create(libexec, "python3.12")
    system libexec/"bin/python", "-m", "pip", "install", "--no-deps", "."
    bin.install_symlink libexec/"bin/vramq"
  end

  test do
    assert_match "vramq 0.1.0", shell_output("#{bin}/vramq --version")
  end
end
