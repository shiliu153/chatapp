/** 回声只保存当前账号的一份文字草稿。图片始终留在编辑页内存中。 */
export function readPostDraft(userId: number): string {
  try {
    return localStorage.getItem(`post_draft:${userId}`) ?? ''
  } catch {
    return ''
  }
}

/** 每次最多写 500 字,同步完成,避免页面卸载或发布成功后旧定时器回写。 */
export function savePostDraft(userId: number, text: string): boolean {
  try {
    const key = `post_draft:${userId}`
    if (text.trim()) localStorage.setItem(key, text)
    else localStorage.removeItem(key)
    return true
  } catch {
    // 隐私模式或空间不足时仍可编辑和发布,由页面提醒离开会丢失。
    return false
  }
}
