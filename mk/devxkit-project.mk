# Optional devxkit Make convenience — not required for adoption.
#
# Primary usage from any project repo:
#   devxkit project doctor
#   devxkit context build
#   devxkit db snapshot
#
# Include this file only if you want Make aliases. Override DEVXKIT when needed.

DEVXKIT ?= devxkit

.PHONY: agent-context db-snapshot devxkit-doctor

agent-context:
	$(DEVXKIT) context build

db-snapshot:
	$(DEVXKIT) db snapshot

devxkit-doctor:
	$(DEVXKIT) project doctor
