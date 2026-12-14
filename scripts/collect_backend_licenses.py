"""Collect notices from the Python distributions installed in the backend image."""

import re
import sys
from importlib.metadata import distributions
from pathlib import Path


def collect() -> str:
    sections: list[str] = []
    for package in sorted(distributions(), key=lambda item: item.metadata["Name"].lower()):
        name = package.metadata["Name"]
        texts: list[str] = []
        for file in sorted(package.files or [], key=str):
            if not (
                re.match(
                    r"^(licen[sc]e|copying|notice|copyright)(?:[._-].*)?$",
                    file.name,
                    re.I,
                )
                or any(part.lower() == "licenses" for part in file.parts)
            ):
                continue
            path = Path(package.locate_file(file))
            if path.is_file():
                texts.append(f"{file}\n\n{path.read_text(encoding='utf-8', errors='replace')}")
        license_name = package.metadata.get("License-Expression") or package.metadata.get("License")
        if not texts:
            raise RuntimeError(f"Missing license text for {name}=={package.version}")
        if not license_name:
            license_name = "; ".join(
                item for item in package.metadata.get_all("Classifier", []) if item.startswith("License ::")
            )
        sections.append(
            f"{name}=={package.version}\n"
            f"License: {license_name or 'See upstream license'}\n"
            f"Source: https://pypi.org/project/{name}/{package.version}/#files\n\n" + "\n\n".join(texts)
        )
    return "\n\n============================================================\n\n".join(sections) + "\n"


if __name__ == "__main__":
    output = Path(sys.argv[1])
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(collect(), encoding="utf-8")
