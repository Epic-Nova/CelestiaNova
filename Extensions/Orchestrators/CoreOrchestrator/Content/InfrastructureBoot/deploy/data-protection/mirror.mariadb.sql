-- Apply only to a new dedicated staging DB after staging.mariadb.sql.
DELIMITER //
BEGIN NOT ATOMIC
    IF DATABASE() IS NULL OR LEFT(LOWER(DATABASE()), 8) <> 'staging_' OR NOT EXISTS (
        SELECT 1 FROM celestia_staging_target WHERE environment='staging') THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'Staging target required';
    END IF;
    CREATE TABLE IF NOT EXISTS celestia_staging_mirror (
        target_id VARCHAR(36) PRIMARY KEY,
        mirror_id VARCHAR(36) NOT NULL UNIQUE,
        generation BIGINT NOT NULL DEFAULT 0,
        policy_id VARCHAR(64),
        refreshed_at TIMESTAMP NULL DEFAULT NULL,
        FOREIGN KEY (target_id) REFERENCES celestia_staging_target(target_id)
    ) ENGINE=InnoDB;
    INSERT INTO celestia_staging_mirror (target_id, mirror_id)
        SELECT target_id, UUID() FROM celestia_staging_target
        WHERE consumed_at IS NULL AND NOT EXISTS (SELECT 1 FROM celestia_staging_mirror);
    SELECT target_id, mirror_id, generation FROM celestia_staging_mirror;
END//
DELIMITER ;
