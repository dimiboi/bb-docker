# Backup and restore delta

## REMOVED Requirements

### Requirement: Backups preserve essential deployment state

**Reason**: Repository-managed disaster recovery is retired.

**Migration**: The owner manages any independent protection of controller data, uploaded files, worker storage and applications.

### Requirement: Service image archives are optional

**Reason**: Recovery of the current deployment uses local verified images only.

**Migration**: Stop generating Docker image archives. Existing image-free backups can lose their local image prerequisites after cleanup.

### Requirement: Backups verify the capture before publication

**Reason**: There is no deployment capture, publication or retention cycle for backups.

**Migration**: Remove automatic and manual capture. Leave old captures and their checksums untouched.

### Requirement: Restore requires an exact verified backup and a verified pre-restore snapshot

**Reason**: The deployer no longer accepts restore requests or writes pre-restore snapshots.

**Migration**: Handle recovery from storage loss separately from software deployment.

### Requirement: Restore replaces captured state and preserves excluded live worker paths

**Reason**: Directory swaps and volume clearing are outside the deployment contract.

**Migration**: Reuse persistent paths in place. Refer destructive work to separate owner maintenance.

### Requirement: Verified captures distinguish plugin compatibility from archive integrity

**Reason**: There are no new backup manifests to classify.

**Migration**: Record the verified upstream source on the current deployment and verify both live source fields.

### Requirement: Worker restore through a release requires evidence of a matching source

**Reason**: The repository no longer reconciles a worker from backup metadata.

**Migration**: Use the current release and existing owned home for deployment recovery. Do not interpret legacy backup formats.
