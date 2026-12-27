"""Import the extension modules from the APK's native library directory.

Android 10 and later refuse to load a native library from the app's own writable
data directory when the app targets API 29 or above. This app targets 34, so the
extension modules cannot live in the files directory, however they got there: the
linker refuses with "not accessible for the namespace".

They live in the APK's lib/<abi>/ instead, where the package manager puts them in
the app's native library directory at install time. To be extracted at all they
have to be named lib<module>.so, which is not a name Python's default finder
looks for. So this finder maps a module name to that file and lets the standard
extension loader do the rest: dlopen, PyInit_<name>, and the module object.
"""

import importlib.machinery
import importlib.util
import os
import sys


class NativeLibraryFinder:
    """<native dir>/lib<name>.so is the module <name>."""

    def __init__(self, directory: str):
        self.directory = directory

    def find_spec(self, fullname, path=None, target=None):
        if "." in fullname or not self.directory:
            return None
        candidate = os.path.join(self.directory, "lib" + fullname + ".so")
        if not os.path.exists(candidate):
            return None
        loader = importlib.machinery.ExtensionFileLoader(fullname, candidate)
        return importlib.util.spec_from_file_location(fullname, candidate, loader=loader)

    def invalidate_caches(self):
        return None


def install(directory: str) -> NativeLibraryFinder:
    finder = NativeLibraryFinder(directory)
    sys.meta_path.insert(0, finder)
    return finder
