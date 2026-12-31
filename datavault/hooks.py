app_name = "datavault"
app_title = "Datavault"
app_publisher = "Datavault"
app_description = "Secure Data Management Platform"
app_email = "keithspence1907@outlook.com"
app_license = "mit"

# Apps
# ------------------

# required_apps = []

# Current Frappe v16 navigation: Apps screen -> Datavault Dock -> module Sidebar.
# The legacy Desktop Icon grid is intentionally not used for new installations.
add_to_apps_screen = [
	{
		"name": "datavault",
		"logo": "/assets/datavault/images/datavault.svg",
		"title": "Datavault",
		"route": "/desk/datavault-home",
		"has_permission": "datavault.api.permission.has_app_permission",
		"sequence_id": 50,
	}
]

# The dock, the rail down the left of the desk, is a document rather than a hook. Author it in
# Manage Dock on a developer-mode site and press Export to App, and it is written to
# `datavault/dock/datavault/datavault.json` for git to carry. An app that ships none has no
# rail: its sidebar gets a switcher in the header instead.
#
# A companion app, one that extends a host app rather than standing on its own, says so with
# `mount_on` on that same record, and its entries are appended to the host's rail. Mounting keeps
# the companion off the apps screen, so it takes precedence over any add_to_apps_screen above.

# Includes in <head>
# ------------------

# include js, css files in header of desk.html
app_include_css = "/assets/datavault/css/datavault_search.css"
# app_include_js = "/assets/datavault/js/datavault.js"

# Datavault uses raw spreadsheet values and infers combination types per row.
# Frappe 16 otherwise validates these columns as ordinary Entry Link fields.
data_import_providers = {
	"Datavault Entry": "datavault.import_provider.DatavaultEntryImportProvider",
}

# The standard Data Import document owns preview and background import jobs.
# Use a subclass only to select Datavault's whitespace-preserving CSV reader;
# DatavaultImporter delegates every other DocType to Frappe's native factory.
extend_doctype_class = {
	"Data Import": "datavault.import_runtime.DatavaultDataImport",
}

# Frappe's list Export action and Data Import template download both use this
# endpoint.  Resolve Datavault's Links to their authoritative values while
# retaining the native exporter and delegating every other DocType unchanged.
override_whitelisted_methods = {
	"frappe.desk.search.search_link": "datavault.link_search.search_link",
	"frappe.core.doctype.data_export.exporter.export_data": "datavault.legacy_export.export_data",
	"frappe.core.doctype.data_import.data_import.download_template": "datavault.native_export.download_template",
	"frappe.desk.reportview.export_query": "datavault.native_report_export.export_query",
}

# Use the app-owned Entry template deterministically.  The hook declines every
# other Print Format, leaving Frappe's native template selection unchanged.
get_print_format_template = ["datavault.printing.get_print_format_template"]

# include js, css files in header of web template
# web_include_css = "/assets/datavault/css/datavault.css"
# web_include_js = "/assets/datavault/js/datavault.js"

# include custom scss in every website theme (without file extension ".scss")
# website_theme_scss = "datavault/public/scss/website"

# include js, css files in header of web form
# webform_include_js = {"doctype": "public/js/doctype.js"}
# webform_include_css = {"doctype": "public/css/doctype.css"}

# include js in page
# page_js = {"page" : "public/js/file.js"}

# include js in doctype views
# doctype_js = {"doctype" : "public/js/doctype.js"}
# doctype_list_js = {"doctype" : "public/js/doctype_list.js"}
# doctype_kanban_js = {"doctype" : "public/js/doctype_kanban.js"}
# doctype_tree_js = {"doctype" : "public/js/doctype_tree.js"}
# doctype_calendar_js = {"doctype" : "public/js/doctype_calendar.js"}

# Svg Icons
# ------------------
# include app icons in desk
# app_include_icons = "datavault/public/icons.svg"

# Home Pages
# ----------

# application home page (will override Website Settings)
# home_page = "login"

# website user home page (by Role)
# role_home_page = {
# 	"Role": "home_page"
# }

# Generators
# ----------

# automatically create page for each record of this doctype
# website_generators = ["Web Page"]

# Standard documents that Frappe would otherwise never import.
#
# `frappe.model.sync.IMPORTABLE_DOCTYPES` lists the doctypes a migrate walks by default, and
# Number Card and Dashboard Chart are not among them: since v15 the framework reads those two
# only from the pre-export folder names (`number card/`, `dashboard chart/`) via
# `frappe.utils.dashboard.sync_dashboards`. This app ships the export layout the editor and the
# exporter write (`number_card/`, `dashboard_chart/`), so it declares the doctypes here and
# `get_doc_files` scrubs the names into exactly those folders.
#
# Order is import order: the six cards and four charts are inserted before the dashboard that
# links to them, which `sync_dashboards` reads from `datavault_dashboard/`.
#
# The Dashboard is deliberately not in this list. `frappe.model.sync.remove_orphan_entities`
# treats a standard Dashboard as an orphan unless its file sits under a folder matching
# `*_dashboard` (`create_entity_file_map`), so a dashboard imported from `dashboard/` is created
# by the sync and deleted by the reaper in the same migrate: cards and charts stay, the dashboard
# never appears. `datavault_dashboard/` is the one folder name that satisfies both walks.
importable_doctypes = ["Number Card", "Dashboard Chart"]

# Jinja
# ----------

# add methods and filters to jinja environment
# jinja = {
# 	"methods": "datavault.utils.jinja_methods",
# 	"filters": "datavault.utils.jinja_filters"
# }

# Installation
# ------------

# before_install = "datavault.install.before_install"
before_install = "datavault.database.require_supported_engine"
after_install = "datavault.search.indexes.ensure_search_indexes"
# Index creation never aborts a migrate (it reports what it could not create), and the second
# hook is silent unless the migrate left a surface behind: a site that answers "No dashboard
# named Datavault Overview" should say so in the migrate output, not only in the browser.
after_migrate = [
	"datavault.search.indexes.ensure_search_indexes",
	"datavault.privacy.apply_global_search_posture",
	"datavault.checks.report_after_migrate",
]

# Uninstallation
# ------------

# before_uninstall = "datavault.uninstall.before_uninstall"
# after_uninstall = "datavault.uninstall.after_uninstall"

# Integration Setup
# ------------------
# To set up dependencies/integrations with other apps
# Name of the app being installed is passed as an argument

# before_app_install = "datavault.utils.before_app_install"
# after_app_install = "datavault.utils.after_app_install"

# Integration Cleanup
# -------------------
# To clean up dependencies/integrations with other apps
# Name of the app being uninstalled is passed as an argument

# before_app_uninstall = "datavault.utils.before_app_uninstall"
# after_app_uninstall = "datavault.utils.after_app_uninstall"

# Build
# ------------------
# To hook into the build process

# after_build = "datavault.build.after_build"

# To hook into the build process of other apps
# The list of apps being built is passed as an argument

# after_app_build = "datavault.build.after_app_build"

# Desk Notifications
# ------------------
# See frappe.core.notifications.get_notification_config

# notification_config = "datavault.notifications.get_notification_config"

# Awesome Bar
# -----------
# Extra search results: list of dicts with label, description, route, index.
# route: ["List", "ToDo"], "/desk/docs/some/page", or "https://example.com"
# awesomebar_search = ["datavault.search.awesomebar_results"]

# Permissions
# -----------
# Permissions evaluated in scripted ways

# permission_query_conditions = {
# 	"Event": "frappe.desk.doctype.event.event.get_permission_query_conditions",
# }
#
# has_permission = {
# 	"Event": "frappe.desk.doctype.event.event.has_permission",
# }

# Document Events
# ---------------
# Hook on document methods and events

# doc_events = {
# 	"*": {
# 		"on_update": "method",
# 		"on_cancel": "method",
# 		"on_trash": "method"
# 	}
# }

# Scheduled Tasks
# ---------------

# Opt-in scheduled maintenance: nothing runs until the site sets
# `datavault_maintenance` in its configuration. See datavault/tasks.py.
scheduler_events = {
	"daily": ["datavault.tasks.daily_maintenance"],
	# The import folder is swept hourly: a file dropped in should appear (and, at level 2, import)
	# without anyone opening the Desk. Silent unless `datavault_import_auto` is set.
	"hourly": ["datavault.tasks.hourly_artifact_sweep"],
}
#
# scheduler_events_example = {
# 	"all": [
# 		"datavault.tasks.all"
# 	],
# 	"daily": [
# 		"datavault.tasks.daily"
# 	],
# 	"hourly": [
# 		"datavault.tasks.hourly"
# 	],
# 	"weekly": [
# 		"datavault.tasks.weekly"
# 	],
# 	"monthly": [
# 		"datavault.tasks.monthly"
# 	],
# }

# Testing
# -------

# before_tests = "datavault.install.before_tests"

# Extend DocType Class
# ------------------------------
#
# Specify custom mixins to extend the standard doctype controller.
# extend_doctype_class = {
# 	"Task": "datavault.custom.task.CustomTaskMixin"
# }

# Overriding Methods
# ------------------------------
#
# override_whitelisted_methods = {
# 	"frappe.desk.doctype.event.event.get_events": "datavault.event.get_events"
# }
#
# each overriding function accepts a `data` argument;
# generated from the base implementation of the doctype dashboard,
# along with any modifications made in other Frappe apps
# override_doctype_dashboards = {
# 	"Task": "datavault.task.get_dashboard_data"
# }

# exempt linked doctypes from being automatically cancelled
#
# auto_cancel_exempted_doctypes = ["Auto Repeat"]

# Ignore links to specified DocTypes when deleting documents
# -----------------------------------------------------------

# ignore_links_on_delete = ["Communication", "ToDo"]

# Request Events
# ----------------
# before_request = ["datavault.utils.before_request"]
# after_request = ["datavault.utils.after_request"]

# Job Events
# ----------
# before_job = ["datavault.utils.before_job"]
# after_job = ["datavault.utils.after_job"]

# User Data Protection
# --------------------

# user_data_fields = [
# 	{
# 		"doctype": "{doctype_1}",
# 		"filter_by": "{filter_by}",
# 		"redact_fields": ["{field_1}", "{field_2}"],
# 		"partial": 1,
# 	},
# 	{
# 		"doctype": "{doctype_2}",
# 		"filter_by": "{filter_by}",
# 		"partial": 1,
# 	},
# 	{
# 		"doctype": "{doctype_3}",
# 		"strict": False,
# 	},
# 	{
# 		"doctype": "{doctype_4}"
# 	}
# ]

# Authentication and authorization
# --------------------------------

# auth_hooks = [
# 	"datavault.auth.validate"
# ]

# on_social_login = "datavault.auth.on_social_login"

# Automatically update python controller files with type annotations for this app.
# export_python_type_annotations = True

# default_log_clearing_doctypes = {
# 	"Logging DocType Name": 30  # days to retain logs
# }

# Translation
# ------------
# Keep this empty so the app's own messages are included in its gettext catalog.
# Frappe's default Babel extractors cover our Python, Desk JS, Vue, Jinja, and
# DocType/workspace JSON sources; no custom extractor is needed here.
ignore_translatable_strings_from = []
