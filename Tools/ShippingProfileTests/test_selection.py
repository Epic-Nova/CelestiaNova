import json
from pathlib import Path
import subprocess
import tempfile
import unittest


SELECTOR = Path(__file__).resolve().parents[2] / "Utilities/SelectExtensionClosure.cmake"


class ShippingProfileTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.source = Path(temp.name)

    def extension(self, folder, identifier, **definition):
        root = self.source / "Extensions" / folder
        (root / "Source").mkdir(parents=True)
        (root / "Source/Module.cpp").touch()
        descriptor = root / "Extension.json"
        descriptor.write_text(json.dumps({"id": identifier, "file": "libModule.so", **definition}), encoding="utf-8")
        return descriptor

    def configure(self, code):
        (self.source / "CMakeLists.txt").write_text(
            "cmake_minimum_required(VERSION 3.19)\n"
            "project(ShippingProfileFixture LANGUAGES NONE)\n"
            f'include("{SELECTOR.as_posix()}")\n'
            + code,
            encoding="utf-8",
        )
        return subprocess.run(
            ["cmake", "-S", str(self.source), "-B", str(self.source / "build")],
            capture_output=True,
            text=True,
            timeout=15,
        )

    def test_selects_compile_runtime_and_parameter_dependencies_once(self):
        self.extension("Core/Base", "base")
        self.extension("Services/Runtime", "runtime", extensionDependencies=["base"])
        self.extension("Services/Parent", "parent", dependencies=["base"])
        self.extension(
            "Services/Gateway",
            "gateway",
            dependencies=["base"],
            extensionDependencies=["runtime"],
            parameterSchema={"parents": ["parent"]},
        )
        self.extension("Services/Other", "other", dependencies=["unselected-missing-dependency"])
        result = self.configure(
            'nova_select_extension_closure("${CMAKE_SOURCE_DIR}/Extensions"\n'
            '  "Core/Base;Services/Runtime;Services/Parent;Services/Gateway;Services/Other" "gateway;runtime" modules folders)\n'
            'message(STATUS "ORDER=${modules}")\n'
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("ORDER=base;runtime;parent;gateway", result.stdout)

    def test_missing_and_cyclic_dependencies_fail_configuration(self):
        self.extension("Services/Gateway", "gateway", dependencies=["missing"])
        self.extension("Services/Cycle", "cycle", dependencies=["cycle"])
        for selected, expected in (("gateway", "gateway -> missing"), ("cycle", "cycle -> cycle")):
            with self.subTest(selected=selected):
                result = self.configure(
                    'nova_select_extension_closure("${CMAKE_SOURCE_DIR}/Extensions"\n'
                    f'  "Services/Gateway;Services/Cycle" "{selected}" modules folders)\n'
                )
                self.assertNotEqual(result.returncode, 0, result.stdout)
                self.assertIn(expected, result.stderr)

    def test_third_party_hook_is_restricted_to_services(self):
        core_service = self.extension("Core/KeyForge", "keyforge", extensionKind="service")
        result = self.configure(
            f'nova_require_service_dependencies("Core/KeyForge" "{core_service.as_posix()}")\n'
            'nova_require_service_dependencies("Services/Gateway" "")\n'
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        mislabeled = self.extension("Orchestrators/Fake", "fake", extensionKind="service")
        result = self.configure(
            f'nova_require_service_dependencies("Orchestrators/Fake" "{mislabeled.as_posix()}")\n'
        )
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn("Only services can declare third-party CMake dependencies", result.stderr)


if __name__ == "__main__":
    unittest.main()
