"""Build the CPython extension with the same floating-point rules as the reference."""
import sys
from setuptools import Extension, setup

if sys.implementation.name != "cpython" or sys.byteorder != "little":
    raise RuntimeError("IndexPier needs little-endian CPython")

setup(ext_modules=[Extension(
    "indexpier._native", ["src/indexpier/_native.cpp"], language="c++",
    depends=["src/indexpier/_mapped.hpp"],
    extra_compile_args=["-std=c++17", "-O3", "-ffp-contract=off"],
)])
