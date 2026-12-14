app_name = "auto_pex"
app_title = "Auto Pex"
app_publisher = "SRIAAS"
app_description = "Automated medication template and practitioner mapping for Patient Encounters"
app_email = "webdevelopersriaas@gmail.com"
app_license = "mit"

doc_events = {
    "Patient Encounter": {
        "before_save": [
            "auto_pex.api.encounter_hooks.apply_auto_pex_mapping",
        ],
        "on_update": "auto_pex.ai.workflow.on_encounter_update",
    },
}

after_install = "auto_pex.ai.setup.setup"
after_migrate = "auto_pex.ai.setup.setup"
doctype_js = {"Patient Encounter": "public/js/ai_followup.js"}
has_permission = {
    "Auto Pex AI Draft": "auto_pex.ai.workflow.draft_permission",
    "Auto Pex AI Audit Snapshot": "auto_pex.ai.audit_storage.private_permission",
    "Auto Pex AI Audit Source": "auto_pex.ai.audit_storage.private_permission",
}
permission_query_conditions = {
    "Auto Pex AI Draft": "auto_pex.ai.workflow.draft_query",
    "Auto Pex AI Audit Snapshot": "auto_pex.ai.audit_storage.private_query",
    "Auto Pex AI Audit Source": "auto_pex.ai.audit_storage.private_query",
}
scheduler_events = {"hourly": ["auto_pex.ai.workflow.expire_jobs"]}

# Apps
# ------------------

# required_apps = []

# Each item in the list will be shown as an app in the apps page
# add_to_apps_screen = [
# 	{
# 		"name": "auto_pex",
# 		"logo": "/assets/auto_pex/logo.png",
# 		"title": "Auto Pex",
# 		"route": "/auto_pex",
# 		"has_permission": "auto_pex.api.permission.has_app_permission"
# 	}
# ]

# Includes in <head>
# ------------------

# include js, css files in header of desk.html
# app_include_css = "/assets/auto_pex/css/auto_pex.css"
# app_include_js = "/assets/auto_pex/js/auto_pex.js"

# include js, css files in header of web template
# web_include_css = "/assets/auto_pex/css/auto_pex.css"
# web_include_js = "/assets/auto_pex/js/auto_pex.js"

# include custom scss in every website theme (without file extension ".scss")
# website_theme_scss = "auto_pex/public/scss/website"

# include js, css files in header of web form
# webform_include_js = {"doctype": "public/js/doctype.js"}
# webform_include_css = {"doctype": "public/css/doctype.css"}

# include js in page
# page_js = {"page" : "public/js/file.js"}

# include js in doctype views
# doctype_js = {"doctype" : "public/js/doctype.js"}
# doctype_list_js = {"doctype" : "public/js/doctype_list.js"}
# doctype_tree_js = {"doctype" : "public/js/doctype_tree.js"}
# doctype_calendar_js = {"doctype" : "public/js/doctype_calendar.js"}

# Svg Icons
# ------------------
# include app icons in desk
# app_include_icons = "auto_pex/public/icons.svg"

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

# Jinja
# ----------

# add methods and filters to jinja environment
# jinja = {
# 	"methods": "auto_pex.utils.jinja_methods",
# 	"filters": "auto_pex.utils.jinja_filters"
# }

# Installation
# ------------

# before_install = "auto_pex.install.before_install"
# after_install = "auto_pex.install.after_install"

# Uninstallation
# ------------

# before_uninstall = "auto_pex.uninstall.before_uninstall"
# after_uninstall = "auto_pex.uninstall.after_uninstall"

# Integration Setup
# ------------------
# To set up dependencies/integrations with other apps
# Name of the app being installed is passed as an argument

# before_app_install = "auto_pex.utils.before_app_install"
# after_app_install = "auto_pex.utils.after_app_install"

# Integration Cleanup
# -------------------
# To clean up dependencies/integrations with other apps
# Name of the app being uninstalled is passed as an argument

# before_app_uninstall = "auto_pex.utils.before_app_uninstall"
# after_app_uninstall = "auto_pex.utils.after_app_uninstall"

# Desk Notifications
# ------------------
# See frappe.core.notifications.get_notification_config

# notification_config = "auto_pex.notifications.get_notification_config"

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

# DocType Class
# ---------------
# Override standard doctype classes

# override_doctype_class = {
# 	"ToDo": "custom_app.overrides.CustomToDo"
# }

# Document Events
# ---------------
# Hook on document methods and events

# Scheduled Tasks
# ---------------

# scheduler_events = {
# 	"all": [
# 		"auto_pex.tasks.all"
# 	],
# 	"daily": [
# 		"auto_pex.tasks.daily"
# 	],
# 	"hourly": [
# 		"auto_pex.tasks.hourly"
# 	],
# 	"weekly": [
# 		"auto_pex.tasks.weekly"
# 	],
# 	"monthly": [
# 		"auto_pex.tasks.monthly"
# 	],
# }

# Testing
# -------

# before_tests = "auto_pex.install.before_tests"

# Overriding Methods
# ------------------------------
#
# override_whitelisted_methods = {
# 	"frappe.desk.doctype.event.event.get_events": "auto_pex.event.get_events"
# }
#
# each overriding function accepts a `data` argument;
# generated from the base implementation of the doctype dashboard,
# along with any modifications made in other Frappe apps
# override_doctype_dashboards = {
# 	"Task": "auto_pex.task.get_dashboard_data"
# }

# exempt linked doctypes from being automatically cancelled
#
# auto_cancel_exempted_doctypes = ["Auto Repeat"]

# Ignore links to specified DocTypes when deleting documents
# -----------------------------------------------------------

# ignore_links_on_delete = ["Communication", "ToDo"]

# Request Events
# ----------------
# before_request = ["auto_pex.utils.before_request"]
# after_request = ["auto_pex.utils.after_request"]

# Job Events
# ----------
# before_job = ["auto_pex.utils.before_job"]
# after_job = ["auto_pex.utils.after_job"]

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
# 	"auto_pex.auth.validate"
# ]

# Automatically update python controller files with type annotations for this app.
# export_python_type_annotations = True

# default_log_clearing_doctypes = {
# 	"Logging DocType Name": 30  # days to retain logs
# }

# Translation
# ------------
# List of apps whose translatable strings should be excluded from this app's translations.
# ignore_translatable_strings_from = []
