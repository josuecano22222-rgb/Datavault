# Copyright (c) 2026, Datavault and contributors
# For license information, please see license.txt

from datavault.value_document import DatavaultValueDocument


class EmailDatavault(DatavaultValueDocument):
	value_field = "email_address"
	case_insensitive = True
