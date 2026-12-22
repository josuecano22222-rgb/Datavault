# Copyright (c) 2026, Datavault and contributors
# For license information, please see license.txt

from datavault.value_document import DatavaultValueDocument


class IPDatavault(DatavaultValueDocument):
	value_field = "ipv4_or_ipv6"
	case_insensitive = True
