from setuptools import find_packages, setup

name = "factory_customizations"
version = "0.0.1"
description = "General Accounting Custody Management for ERPNext v16 (Custody Request, Custody, Custody Settlement)."

setup(
    name=name,
    version=version,
    description=description,
    long_description=description,
    author="Factory Customizations",
    author_email="admin@example.com",
    packages=find_packages(),
    include_package_data=True,
    zip_safe=False,
    python_requires=">=3.10",
    install_requires=["frappe"],
)
