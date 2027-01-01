## REMOVED Requirements

### Requirement: Auto-Quiet Is Optional And Soft-Fail

**Reason**: Free GPU memory cannot distinguish the service's own work from another application's needs. Each worker already limits its own work.
**Migration**: Select quiet mode manually when needed. Existing automatic settings have no effect. Check the saved mode after an upgrade and change it if necessary.
