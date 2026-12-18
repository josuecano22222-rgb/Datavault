# Copyright (c) 2026, Datavault and contributors
# For license information, please see license.txt

from datavault.value_document import DatavaultValueDocument


class PasswordDatavault(DatavaultValueDocument):
	value_field = "password"
