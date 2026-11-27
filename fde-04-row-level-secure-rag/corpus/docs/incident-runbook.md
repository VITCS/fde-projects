---
id: incident-runbook
title: Production Incident Runbook
owner: engineering
classification: internal
acl: group:engineering
---
# Production Incident Runbook

## Paging on-call
Page the on-call engineer through the incident tool with the command page-oncall followed by the service name. If nobody acknowledges within ten minutes, the page escalates to the engineering manager.

## Severity levels
SEV1 means robots are stopped at a customer site; SEV2 means degraded fleet performance; SEV3 means an internal tool is broken.

## After the incident
Write a blameless post-mortem within five working days and track every action item to completion.
