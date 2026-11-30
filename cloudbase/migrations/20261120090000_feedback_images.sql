BEGIN;
ALTER TABLE matchlog_private.capture_log_batches ADD COLUMN IF NOT EXISTS pictures jsonb;
CREATE OR REPLACE FUNCTION public.matchlog_submit_diagnostics_v3(batch jsonb)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
    caller text := matchlog_private.anonymous_owner();
    pics jsonb := batch->'pictures';
    pic jsonb;
    base jsonb := batch - 'pictures';
    result jsonb;
BEGIN
    IF octet_length(batch::text)>705000 OR batch->'index' IS DISTINCT FROM '0'::jsonb
       OR jsonb_typeof(pics) IS DISTINCT FROM 'array' THEN RAISE EXCEPTION 'Invalid attachments'; END IF;
    IF jsonb_array_length(pics) NOT BETWEEN 1 AND 2 THEN RAISE EXCEPTION 'Invalid attachment count'; END IF;
    FOR pic IN SELECT value FROM jsonb_array_elements(pics) LOOP
        IF jsonb_typeof(pic)<>'string' OR length(pic#>>'{}') NOT BETWEEN 12 AND 320000
           OR left(pic#>>'{}',4)<>'/9j/' OR right(encode(decode(pic#>>'{}','base64'),'hex'),4)<>'ffd9'
        THEN RAISE EXCEPTION 'Invalid JPEG'; END IF;
    END LOOP;
    PERFORM pg_advisory_xact_lock(hashtextextended(caller, 1));
    IF (SELECT count(*) FROM matchlog_private.capture_log_batches b WHERE b.owner=caller
        AND b.pictures IS NOT NULL AND b.received_at>now()-interval '1 day'
        AND b.receipt<>batch->>'receipt')>=8 THEN RAISE EXCEPTION 'Daily attachment limit'; END IF;
    IF NOT (base ? 'feedback') THEN base:=base||jsonb_build_object('feedback','附相关截图'); END IF;
    result:=public.matchlog_submit_diagnostics_v2(base);
    UPDATE matchlog_private.capture_log_batches b SET pictures=pics
      WHERE b.owner=caller AND b.receipt=batch->>'receipt' AND b.batch_index=0
        AND (b.pictures IS NULL OR b.pictures=pics);
    IF NOT FOUND THEN RAISE EXCEPTION 'Conflicting attachments'; END IF;
    RETURN result;
END;
$$;
REVOKE ALL ON FUNCTION public.matchlog_submit_diagnostics_v3(jsonb) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.matchlog_submit_diagnostics_v3(jsonb) TO anon;
NOTIFY pgrst, 'reload schema';
COMMIT;
