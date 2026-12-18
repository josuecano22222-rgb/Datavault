import json
import unittest
from pathlib import Path

from datavault import hooks


class ImportMetadataTests(unittest.TestCase):
	def test_datavault_provider_is_registered(self):
		self.assertEqual(
			hooks.data_import_providers["Datavault Entry"],
			"datavault.import_provider.DatavaultEntryImportProvider",
		)

	def test_entry_is_importable_without_disabling_standard_export(self):
		path = (
			Path(__file__).resolve().parents[1]
			/ "datavault"
			/ "doctype"
			/ "datavault_entry"
			/ "datavault_entry.json"
		)
		metadata = json.loads(path.read_text())
		self.assertEqual(metadata["allow_import"], 1)
		permission = metadata["permissions"][0]
		self.assertEqual(permission["import"], 1)
		self.assertEqual(permission["export"], 1)


if __name__ == "__main__":
	unittest.main()
