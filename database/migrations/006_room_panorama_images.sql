ALTER TABLE room_images DROP CONSTRAINT IF EXISTS room_images_kind_check;
ALTER TABLE room_images ADD CONSTRAINT room_images_kind_check
    CHECK (kind IN ('cover', 'interior', 'panorama'));
