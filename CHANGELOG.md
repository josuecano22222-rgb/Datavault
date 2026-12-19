# Changelog

## Unreleased

- Support all 56 credential combinations, including any non-empty combination
  of email, username, and phone identifiers with optional URL, domain, and IP.

## 1.1.0 — 2026-12-19

- Add a complete Arabic gettext catalog and Frappe PO/MO compilation workflow.
- Translate Datavault backend validation, import, search, and export messages, as
  well as the Vue console, search, filter builder, and accessibility labels.
- Use Frappe theme colors in the console and respect the site's theme instead of
  overriding it based on the browser's operating-system preference.
- Fix gettext catalog metadata so Frappe and Babel can read and compile the PO file.

## 1.0.0 — 2026-12-18

First stable release of Datavault.

- Provide Datavault Entry management with permission-aware value resolution,
  search, native exports, and printing.
- Support CSV, XLS, and XLSX imports with per-row combination-type inference,
  standard value headers, and Frappe Data Import previews and logs.
- Preserve password text, including whitespace, and carriage returns in XLSX
  exports.
- Ignore Frappe's `__unsaved` row metadata and recognize the supported URL,
  domain, identifier, password, and IP combinations, including the full
  URL/domain/identifier/password/IP combinations.
- Automatically map the observed padded IPv4/IPv6 import header.
- Include regression tests and import/export audit evidence.
