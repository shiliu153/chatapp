-- 关系对账(S3):/internal/pair_list 与 /internal/blacklist_list 都按「对手 id 升序」翻页。
-- im_pair 的主键是 (user_a,user_b),user_b 一侧没有索引 —— 与 002_search_index.sql 修
-- im_conversation 时同一个坑:WHERE user_b=? 会退化成全表扫描。
-- im_blacklist 的主键是 (owner_id,peer_id),「谁把 uid 拉黑了」按 peer_id 过滤同样没索引。
-- 两条都追加 (过滤列,排序列) 的复合索引:两个只读接口因此都是覆盖索引区间扫描,不需要 filesort。
-- 只加索引 不改动任何一行数据 也不改变既有读写语义 旧版本 imserver 可以继续跑。
ALTER TABLE im_pair ADD KEY idx_pair_user_b (user_b, user_a);
ALTER TABLE im_blacklist ADD KEY idx_blacklist_peer (peer_id, owner_id);
