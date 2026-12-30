-- Run via the mariadb client only after staging application migrations.
DELIMITER //
BEGIN NOT ATOMIC
    IF DATABASE() IS NULL OR LEFT(LOWER(DATABASE()), 8) <> 'staging_' THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'Select a staging_ database first';
    END IF;
    CREATE TABLE IF NOT EXISTS celestia_staging_target (
        environment VARCHAR(16) PRIMARY KEY CHECK (environment = 'staging'),
        target_id VARCHAR(36) NOT NULL UNIQUE,
        consumed_at TIMESTAMP NULL DEFAULT NULL
    ) ENGINE=InnoDB;
    INSERT INTO celestia_staging_target (environment, target_id)
    SELECT 'staging', UUID() WHERE NOT EXISTS (SELECT 1 FROM celestia_staging_target);
    SELECT target_id, consumed_at FROM celestia_staging_target;
END//
DELIMITER ;
