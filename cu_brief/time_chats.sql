-- Shared by the native archive and the local CLI/MCP reader. With a record
-- number, resolve just that conversation. Zero walks distinct Time scopes
-- using index seeks, including locally imported threads without a channel row.
WITH RECURSIVE scopes(scope) AS (
    SELECT (SELECT min(scope) FROM records WHERE source='time') WHERE ?1=0
    UNION ALL
    SELECT (SELECT scope FROM records WHERE source='time' AND scope>s.scope
            ORDER BY scope LIMIT 1)
    FROM scopes s WHERE s.scope IS NOT NULL
), requested(scope) AS (
    SELECT scope FROM scopes WHERE scope IS NOT NULL
    UNION ALL
    SELECT scope FROM records WHERE ?1>0 AND id=?1 AND source='time'
)
SELECT coalesce(ch.id,p.id) AS id, s.scope,
       coalesce(nullif(ch.title,''), p.channel, '') AS name,
       coalesce(substr(ch.body,1,1600),'') AS metadata,
       coalesce(p.published,'') AS last_message_at,
       (SELECT count(*) FROM records WHERE source='time' AND scope=s.scope
         AND kind IN ('message','reply')) AS messages
FROM requested s
LEFT JOIN records ch ON ch.source='time' AND ch.scope=s.scope
    AND ch.key='channel' AND ch.kind='channel'
LEFT JOIN records p ON p.id=(
    SELECT id FROM records WHERE source='time' AND scope=s.scope
      AND kind IN ('message','reply') ORDER BY published DESC,id DESC LIMIT 1
)
WHERE NOT EXISTS(SELECT 1 FROM channels c WHERE c.id=s.scope AND c.joined=0)
  AND (ch.id IS NOT NULL OR p.id IS NOT NULL)
ORDER BY last_message_at DESC,name COLLATE NOCASE,id
