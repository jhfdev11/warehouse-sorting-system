-- 仓库系统 MySQL 建表脚本（MySQL 5.7+ / 8.x；InnoDB / utf8mb4）
-- 由 backend/mysql_schema.py 从当前代码的完整表结构生成，请勿手改；改表后重新生成。
-- 初始化入口：python backend/init_mysql.py（自动建库、应用本文件并写入种子数据）
SET NAMES utf8mb4;

CREATE TABLE IF NOT EXISTS `app_settings` (
  `key` VARCHAR(191) NOT NULL,
  `value` TEXT,
  PRIMARY KEY (`key`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS `audit_log` (
  `id` BIGINT NOT NULL AUTO_INCREMENT,
  `user_name` TEXT NOT NULL,
  `role` TEXT,
  `action` TEXT NOT NULL,
  `target` TEXT,
  `at` TEXT NOT NULL,
  PRIMARY KEY (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS `bag_items` (
  `bag_id` BIGINT NOT NULL,
  `scan_id` VARCHAR(191) NOT NULL,
  `seq_in_bag` BIGINT NOT NULL,
  `added_at` TEXT NOT NULL,
  PRIMARY KEY (`bag_id`, `scan_id`),
  UNIQUE KEY `uq_bag_items_1` (`bag_id`, `seq_in_bag`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS `bag_slots` (
  `code` VARCHAR(191) NOT NULL,
  `zone` TEXT NOT NULL,
  `capacity` BIGINT NOT NULL DEFAULT 1,
  `note` TEXT,
  PRIMARY KEY (`code`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS `bags` (
  `bag_id` BIGINT NOT NULL AUTO_INCREMENT,
  `bag_no` VARCHAR(191) NOT NULL,
  `bag_date` VARCHAR(191) NOT NULL,
  `route_no` VARCHAR(191) NOT NULL,
  `seq` BIGINT NOT NULL,
  `zone` TEXT,
  `slot` TEXT,
  `parcel_count` BIGINT NOT NULL DEFAULT 0,
  `status` VARCHAR(255) NOT NULL DEFAULT 'open',
  `created_at` TEXT NOT NULL,
  `is_demo` BIGINT NOT NULL DEFAULT 0,
  `closed_at` TEXT,
  `staged_at` TEXT,
  `shipped_at` TEXT,
  `dispatch_no` TEXT,
  `shift_no` TEXT,
  PRIMARY KEY (`bag_id`),
  UNIQUE KEY `uq_bags_1` (`bag_date`, `route_no`, `seq`),
  UNIQUE KEY `uq_bags_2` (`bag_no`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS `carrier_rule` (
  `prefix` VARCHAR(191) NOT NULL,
  `carrier` TEXT NOT NULL,
  `hits` BIGINT NOT NULL,
  `purity` DOUBLE NOT NULL,
  PRIMARY KEY (`prefix`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS `chutes` (
  `code` VARCHAR(191) NOT NULL,
  `route_no` TEXT,
  `note` TEXT,
  `capacity` BIGINT NOT NULL DEFAULT 60,
  PRIMARY KEY (`code`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS `corrections` (
  `corr_id` BIGINT NOT NULL AUTO_INCREMENT,
  `scan_id` TEXT NOT NULL,
  `field_path` TEXT NOT NULL,
  `old_value` TEXT,
  `new_value` TEXT,
  `corrected_by` TEXT,
  `corrected_at` TEXT NOT NULL,
  `kind` TEXT,
  PRIMARY KEY (`corr_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS `detections` (
  `id` BIGINT NOT NULL AUTO_INCREMENT,
  `scan_id` TEXT NOT NULL,
  `cls` TEXT NOT NULL,
  `conf` DOUBLE,
  `xmin` BIGINT,
  `ymin` BIGINT,
  `xmax` BIGINT,
  `ymax` BIGINT,
  `text` TEXT,
  PRIMARY KEY (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS `dispatches` (
  `dispatch_no` VARCHAR(191) NOT NULL,
  `plate` TEXT,
  `destination` TEXT,
  `created_at` TEXT,
  `departed_at` TEXT,
  `shift_no` TEXT,
  PRIMARY KEY (`dispatch_no`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS `documents` (
  `doc_no` VARCHAR(191) NOT NULL,
  `kind` TEXT NOT NULL,
  `status` VARCHAR(255) NOT NULL DEFAULT 'pending',
  `confirmed_by` TEXT,
  `confirmed_at` TEXT,
  `note` TEXT,
  PRIMARY KEY (`doc_no`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS `exceptions` (
  `id` BIGINT NOT NULL AUTO_INCREMENT,
  `scan_id` TEXT,
  `biz_no` TEXT,
  `kind` TEXT NOT NULL,
  `reason` TEXT,
  `carrier` TEXT,
  `segment` TEXT,
  `operator` TEXT,
  `at` VARCHAR(191) NOT NULL,
  PRIMARY KEY (`id`),
  KEY `ix_exc_at` (`at`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS `inventory_txn` (
  `id` BIGINT NOT NULL AUTO_INCREMENT,
  `direction` TEXT NOT NULL,
  `event` TEXT NOT NULL,
  `biz_no` TEXT,
  `bag_no` TEXT,
  `ref_no` TEXT,
  `qty` DOUBLE NOT NULL DEFAULT 1,
  `at` VARCHAR(191) NOT NULL,
  PRIMARY KEY (`id`),
  KEY `ix_txn_at` (`at`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS `messages` (
  `id` BIGINT NOT NULL AUTO_INCREMENT,
  `from_name` TEXT NOT NULL,
  `to_name` TEXT NOT NULL,
  `text` TEXT NOT NULL,
  `at` TEXT NOT NULL,
  `read_at` TEXT,
  PRIMARY KEY (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS `products` (
  `sku_id` VARCHAR(191) NOT NULL,
  `name` TEXT NOT NULL,
  `alias` TEXT,
  `category` TEXT,
  `unit` VARCHAR(255) DEFAULT '件',
  PRIMARY KEY (`sku_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS `reminders` (
  `id` VARCHAR(64) NOT NULL,
  `group_id` VARCHAR(64),
  `content` TEXT,
  `remind_at` VARCHAR(19),
  `created_by` VARCHAR(64),
  `callback_url` TEXT,
  `status` VARCHAR(16),
  `created_at` VARCHAR(19),
  PRIMARY KEY (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS `review_suggestions` (
  `scan_id` VARCHAR(191) NOT NULL,
  `fields` TEXT,
  `note` TEXT,
  `source` TEXT,
  `model` TEXT,
  `created_at` TEXT NOT NULL,
  PRIMARY KEY (`scan_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS `routes` (
  `route_no` VARCHAR(191) NOT NULL,
  `name` TEXT,
  `zone` TEXT,
  `shift_no` TEXT,
  PRIMARY KEY (`route_no`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS `scan_items` (
  `item_id` BIGINT NOT NULL AUTO_INCREMENT,
  `scan_id` VARCHAR(191) NOT NULL,
  `line_no` BIGINT NOT NULL,
  `product_name` TEXT NOT NULL,
  `sku_id` TEXT,
  `qty` DOUBLE NOT NULL DEFAULT 1,
  `unit` VARCHAR(255) DEFAULT '件',
  `conf` DOUBLE,
  PRIMARY KEY (`item_id`),
  UNIQUE KEY `uq_scan_items_1` (`scan_id`, `line_no`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS `scans` (
  `scan_id` VARCHAR(191) NOT NULL,
  `biz_no` VARCHAR(191) NOT NULL,
  `doc_type` VARCHAR(255) NOT NULL DEFAULT 'inbound',
  `doc_date` VARCHAR(191) NOT NULL,
  `party` TEXT,
  `receiver` TEXT,
  `phone` VARCHAR(191),
  `address` TEXT,
  `carrier` TEXT,
  `segment` TEXT,
  `shelf` VARCHAR(191),
  `pickup_code` TEXT,
  `status` VARCHAR(191) NOT NULL DEFAULT 'pending_review',
  `qty_sum` DOUBLE NOT NULL DEFAULT 1,
  `image_path` TEXT,
  `detect_ms` BIGINT,
  `ocr_ms` BIGINT,
  `model_det` TEXT,
  `model_ocr` TEXT,
  `created_at` TEXT NOT NULL,
  `is_demo` BIGINT NOT NULL DEFAULT 0,
  `confirmed_at` TEXT,
  `in_at` TEXT,
  `out_at` TEXT,
  `reviewer` TEXT,
  `note` TEXT,
  `sharpness` DOUBLE,
  `seg_sharpness` DOUBLE,
  `enrich_status` TEXT,
  `enrich_started_at` TEXT,
  `trip_id` TEXT,
  `chute` TEXT,
  `bag_no` TEXT,
  `stage` TEXT,
  `weight_kg` DOUBLE,
  `_gen_active_biz_no` VARCHAR(191) GENERATED ALWAYS AS (CASE WHEN `status` <> 'rejected' THEN `biz_no` ELSE NULL END) STORED,
  PRIMARY KEY (`scan_id`),
  UNIQUE KEY `ux_scans_biz` (`_gen_active_biz_no`),
  KEY `ix_scans_date` (`doc_date`),
  KEY `ix_scans_phone` (`phone`),
  KEY `ix_scans_shelf` (`shelf`),
  KEY `ix_scans_status` (`status`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS `segment_map` (
  `carrier` VARCHAR(191) NOT NULL,
  `prefix` VARCHAR(191) NOT NULL,
  `route_no` TEXT NOT NULL,
  `note` TEXT,
  PRIMARY KEY (`carrier`, `prefix`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS `sessions` (
  `token` VARCHAR(191) NOT NULL,
  `user_id` BIGINT NOT NULL,
  `created_at` TEXT NOT NULL,
  `expires_at` TEXT NOT NULL,
  `last_seen` TEXT,
  PRIMARY KEY (`token`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS `shelves` (
  `code` VARCHAR(191) NOT NULL,
  `zone` TEXT,
  `capacity` BIGINT NOT NULL DEFAULT 20,
  `note` TEXT,
  PRIMARY KEY (`code`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS `shifts` (
  `shift_no` VARCHAR(191) NOT NULL,
  `name` TEXT,
  `depart_time` TEXT,
  PRIMARY KEY (`shift_no`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS `trips` (
  `trip_no` VARCHAR(191) NOT NULL,
  `arrived_at` TEXT,
  `plate` TEXT,
  `note` TEXT,
  PRIMARY KEY (`trip_no`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS `upstream_bags` (
  `id` BIGINT NOT NULL AUTO_INCREMENT,
  `bag_no` VARCHAR(191),
  `arrival_date` TEXT,
  `plate` TEXT,
  `arrive_time` TEXT,
  `dock` TEXT,
  `source` TEXT,
  `pieces` BIGINT,
  `weight` DOUBLE,
  `seal_status` TEXT,
  `handyman` TEXT,
  `handover` TEXT,
  `created_at` TEXT,
  `checked_at` VARCHAR(24),
  `image_path` VARCHAR(255),
  PRIMARY KEY (`id`),
  UNIQUE KEY `uq_upstream_bags_1` (`bag_no`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS `upstream_parcels` (
  `id` BIGINT NOT NULL AUTO_INCREMENT,
  `bag_no` VARCHAR(191),
  `seq` BIGINT,
  `biz_no` VARCHAR(191),
  `segment` TEXT,
  `receiver` TEXT,
  `created_at` TEXT,
  PRIMARY KEY (`id`),
  KEY `idx_up_biz` (`biz_no`),
  KEY `idx_up_bag` (`bag_no`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS `users` (
  `user_id` BIGINT NOT NULL AUTO_INCREMENT,
  `name` VARCHAR(191) NOT NULL,
  `role` TEXT NOT NULL,
  `password_hash` TEXT NOT NULL,
  `created_at` TEXT NOT NULL,
  `phone` TEXT,
  `shift_no` TEXT,
  PRIMARY KEY (`user_id`),
  UNIQUE KEY `uq_users_1` (`name`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS `vehicles` (
  `plate` VARCHAR(191) NOT NULL,
  `driver` TEXT,
  `phone` TEXT,
  `vtype` TEXT,
  `capacity` BIGINT,
  `note` TEXT,
  PRIMARY KEY (`plate`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS `weighings` (
  `id` BIGINT NOT NULL AUTO_INCREMENT,
  `kind` TEXT NOT NULL,
  `ref` TEXT NOT NULL,
  `weight_kg` DOUBLE NOT NULL,
  `expected_kg` DOUBLE,
  `diff_kg` DOUBLE,
  `diff_pct` DOUBLE,
  `tolerance_pct` DOUBLE,
  `status` VARCHAR(255) NOT NULL DEFAULT 'ok',
  `operator` TEXT,
  `note` TEXT,
  `at` TEXT NOT NULL,
  PRIMARY KEY (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
