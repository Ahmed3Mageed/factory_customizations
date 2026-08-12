from setuptools import setup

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
    packages=[
        "factory_customizations",
        "factory_customizations.custody",
        "factory_customizations.custody.doctype",
        "factory_customizations.custody.doctype.custody",
        "factory_customizations.custody.doctype.custody_request",
        "factory_customizations.custody.doctype.custody_settlement",
        "factory_customizations.custody.doctype.custody_settlement_item",
        "factory_customizations.custody.doctype.custody_replenishment",
        "factory_customizations.custody.doctype.employee_reimbursement",
        "factory_customizations.custody.doctype.custody_settlement_history",
        "factory_customizations.custody.doctype.custody_setting",
        "factory_customizations.custody.doctype.custody_setting_default",
        "factory_customizations.accounting",
        "factory_customizations.reports",
        "factory_customizations.reports.custody_outstanding",
        "factory_customizations.reports.custody_settlement_detail",
        "factory_customizations.tests",
    ],
    include_package_data=True,
    zip_safe=False,
    python_requires=">=3.10",
    install_requires=["frappe"],
)
