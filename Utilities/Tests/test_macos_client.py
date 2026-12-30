"""Fast host-side checks. These don't replace the native macOS build."""
from pathlib import Path
import re
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]


class MacClient(unittest.TestCase):
    def test_apple_text_styles_are_unambiguous(self):
        # MacTypes.h also declares bold and italic in the global namespace.
        for folder in ("Source/Private", "Extensions/Core/CanvasCore/Source", "Extensions/Core/AegisCore/Source"):
            for path in (ROOT / folder).rglob("*"):
                if path.suffix not in (".cpp", ".h", ".hpp"):
                    continue
                with self.subTest(file=str(path.relative_to(ROOT))):
                    self.assertIsNone(re.search(r"\|\s*(bold|italic|underline)\b", path.read_text()),
                                      "Qualify the decorator with ftxui:: to avoid Apple SDK collisions")

    def test_keychain_link_dependencies(self):
        # Generate the real service link commands with their Apple branches
        # selected. No SDK, fake system libraries, downloads or cross-link needed.
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            (root / "empty.cpp").touch()
            (root / "CMakeLists.txt").write_text("""
cmake_minimum_required(VERSION 3.19)
project(CheckAppleLinkage LANGUAGES CXX)
set(APPLE TRUE)
set(CMAKE_SYSTEM_NAME Darwin)
foreach(module IN ITEMS Core/KeyForge Services/Infrastructure/NovaHttpTransportService
                        Services/NovaServices/NovaCDNService Services/NovaServices/NovaAuthenticationProviderService)
    get_filename_component(NOVA_PLUGIN_TARGET_NAME "${module}" NAME)
    add_library(${NOVA_PLUGIN_TARGET_NAME} SHARED empty.cpp)
    include("${REPO}/Extensions/${module}/Source/Dependencies.cmake")
endforeach()
""")
            subprocess.run(["cmake", "-S", ".", "-B", "build", "-G", "Ninja", f"-DREPO={ROOT}"],
                           cwd=root, check=True, stdout=subprocess.DEVNULL)
            for target in ("NovaHttpTransportService", "KeyForge", "NovaCDNService", "NovaAuthenticationProviderService"):
                with self.subTest(target=target):
                    commands = subprocess.check_output(["ninja", "-C", "build", "-t", "commands", target],
                                                       cwd=root, text=True)
                    self.assertIn("-DCPPHTTPLIB_OPENSSL_SUPPORT", commands)
                    link = commands.splitlines()[-1]
                    self.assertIn("-framework Security", link)
                    self.assertIn("-framework CoreFoundation", link)


if __name__ == "__main__":
    unittest.main()
