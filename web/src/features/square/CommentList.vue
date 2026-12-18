<script setup lang="ts">
/**
 * 评论与楼中楼(W-5.3 page spec §3.3 / §4 / §9.3)。
 *
 * Ember 口径:
 * - 头像取规范六档:主评论 **32**、楼中楼回复 **28**(原 24 不在档位内,§8.2);
 * - 「回复 / 删除 / 查看全部 N 条回复」一律走文字按钮(§8.2),不再是无样式原生 `<button>`;
 * - 评论输入 = `EmberField`(`maxlength` 200,四态齐全)+ 主按钮「发送」,接口错误落字段 error 格;
 * - 删除从 `window.confirm` 换成 Dialog(§9.3 破坏性确认:明确动词「删除」、默认焦点在「取消」),
 *   **取消则不删、确认才删**这两条语义与旧实现一致,只是换来界面。
 *
 * 业务逻辑零改动:分页(`offset`)、楼中楼展开、`parent_id` 提交与「删父评论连带回复」的计数
 * 算法一行未改。
 */
import { computed, ref, useId } from 'vue'
import Dialog from 'primevue/dialog'
import type { DialogPassThroughOptions } from 'primevue/dialog'
import { parseApiError } from '@/api/error'
import EmberAvatar from '@/components/ember/EmberAvatar.vue'
import EmberButton from '@/components/ember/EmberButton.vue'
import EmberField from '@/components/ember/EmberField.vue'
import { PhX } from '@phosphor-icons/vue'
import * as feedApi from '@/api/feed'
import type { Comment } from '@/api/types'
import { useSessionStore } from '@/stores/session'

const props = defineProps<{ postId: number; comments: Comment[]; count: number; total?: number }>()
const emit = defineEmits<{ added: [Comment]; deleted: [Comment] }>()

const session = useSessionStore()
const text = ref('')
const error = ref('')
const submitting = ref(false)
const offset = ref(props.comments.length)
const loadingMore = ref(false)
const replyTo = ref<Comment | null>(null)
const expanded = ref<Record<number, Comment[]>>({})
const expanding = ref<number | null>(null)

/** 待确认删除的评论;null = 弹层没开(取消与确认都把它清回 null) */
const pendingDelete = ref<Comment | null>(null)

const dialogId = `comment-delete-${useId()}`
const pt: DialogPassThroughOptions = {
  root: { class: 'ember-dialog-panel comment-list__dialog', style: {} },
  mask: { class: 'ember-dialog-panel-mask' },
}

const hasMore = computed(() => props.comments.length < (props.total ?? props.count))

/** 弹层说明:删主评论会连带回复,这个数必须写出来(否则用户以为只删一条) */
const deleteHint = computed(() => {
  const target = pendingDelete.value
  if (!target) return ''
  const extra = target.reply_count > 0 ? `连同 ${target.reply_count} 条回复一起删除,` : ''
  return `${extra}删除后不可恢复。`
})

function isMine(comment: Comment): boolean {
  return session.userId === comment.author.user_id
}

function startReply(comment: Comment) {
  replyTo.value = comment
}

function cancelReply() {
  replyTo.value = null
}

async function onSubmit() {
  const value = text.value.trim()
  error.value = ''
  if (!value) {
    error.value = '评论不能为空'
    return
  }
  submitting.value = true
  try {
    const comment = await feedApi.createComment(props.postId, value, replyTo.value?.id)
    text.value = ''
    replyTo.value = null
    emit('added', comment)
  } catch (e) {
    error.value = parseApiError(e).message
  } finally {
    submitting.value = false
  }
}

async function loadMore() {
  loadingMore.value = true
  try {
    const page = await feedApi.fetchComments(props.postId, 20, offset.value)
    offset.value += page.results.length
    page.results.forEach((item) => emit('added', item))
  } finally {
    loadingMore.value = false
  }
}

async function expandReplies(comment: Comment) {
  expanding.value = comment.id
  try {
    const page = await feedApi.fetchReplies(props.postId, comment.id)
    expanded.value = { ...expanded.value, [comment.id]: page.results }
  } catch (e) {
    error.value = parseApiError(e).message
  } finally {
    expanding.value = null
  }
}

function repliesOf(comment: Comment): Comment[] {
  return expanded.value[comment.id] ?? comment.replies
}

function showMore(comment: Comment): boolean {
  return comment.reply_count > repliesOf(comment).length
}

/** 「删除」只开弹层:取消什么都不发生,确认才发请求 */
function askDelete(comment: Comment) {
  pendingDelete.value = comment
}

function cancelDelete() {
  pendingDelete.value = null
}

async function confirmDelete() {
  const comment = pendingDelete.value
  pendingDelete.value = null
  if (!comment) return
  try {
    await feedApi.deleteComment(props.postId, comment.id)
    if (comment.parent_id !== null && expanded.value[comment.parent_id]) {
      expanded.value = {
        ...expanded.value,
        [comment.parent_id]: expanded.value[comment.parent_id].filter(
          (item) => item.id !== comment.id,
        ),
      }
    }
    emit('deleted', comment)
  } catch (e) {
    error.value = parseApiError(e).message
  }
}
</script>

<template>
  <section class="comment-list">
    <h2 class="comment-list__title">评论 {{ props.count }}</h2>

    <p v-if="props.comments.length === 0" class="comment-list__empty">还没有评论,来说两句</p>

    <ul class="comment-list__items">
      <li v-for="comment in props.comments" :key="comment.id" class="comment-list__item">
        <EmberAvatar :src="comment.author.avatar_url" :name="comment.author.nickname" :size="32" />
        <div class="comment-list__body">
          <span class="comment-list__name">{{ comment.author.nickname || '神秘人' }}</span>
          <p class="comment-list__text">{{ comment.text }}</p>
          <div class="comment-list__actions">
            <EmberButton
              class="comment-list__reply"
              variant="text"
              @click="startReply(comment)"
            >
              回复
            </EmberButton>
            <EmberButton
              v-if="isMine(comment)"
              class="comment-list__delete"
              variant="text"
              data-danger
              @click="askDelete(comment)"
            >
              删除
            </EmberButton>
          </div>

          <ul v-if="repliesOf(comment).length" class="comment-list__replies">
            <li v-for="reply in repliesOf(comment)" :key="reply.id" class="comment-list__reply-item">
              <EmberAvatar
                :src="reply.author.avatar_url"
                :name="reply.author.nickname"
                :size="28"
              />
              <div class="comment-list__body">
                <span class="comment-list__name">{{ reply.author.nickname || '神秘人' }}</span>
                <p class="comment-list__text">
                  <span v-if="reply.reply_to" class="comment-list__at">
                    回复 @{{ reply.reply_to.nickname }}
                  </span>
                  {{ reply.text }}
                </p>
                <div class="comment-list__actions">
                  <EmberButton
                    class="comment-list__reply"
                    variant="text"
                    @click="startReply(reply)"
                  >
                    回复
                  </EmberButton>
                  <EmberButton
                    v-if="isMine(reply)"
                    class="comment-list__delete"
                    variant="text"
                    data-danger
                    @click="askDelete(reply)"
                  >
                    删除
                  </EmberButton>
                </div>
              </div>
            </li>
          </ul>

          <EmberButton
            v-if="showMore(comment)"
            class="comment-list__more"
            variant="text"
            :disabled="expanding === comment.id"
            @click="expandReplies(comment)"
          >
            查看全部 {{ comment.reply_count }} 条回复
          </EmberButton>
        </div>
      </li>
    </ul>

    <EmberButton
      v-if="hasMore"
      class="comment-list__load-more"
      variant="secondary"
      block
      :loading="loadingMore"
      @click="loadMore"
    >
      加载更多评论
    </EmberButton>

    <div class="comment-list__form">
      <div v-if="replyTo" class="comment-list__reply-hint">
        <span>回复 @{{ replyTo.author.nickname || '神秘人' }}</span>
        <button
          type="button"
          class="comment-list__cancel-reply"
          aria-label="取消回复"
          @click="cancelReply"
        >
          <PhX :size="16" aria-hidden="true" />
        </button>
      </div>
      <div class="comment-list__form-row">
        <EmberField
          v-model="text"
          class="comment-list__input"
          :label="replyTo ? `回复 @${replyTo.author.nickname || '神秘人'}` : '写评论'"
          :placeholder="replyTo ? `回复 @${replyTo.author.nickname || '神秘人'}…` : '说点什么…'"
          :maxlength="200"
          :error="error"
          @enter="onSubmit"
        />
        <EmberButton
          class="comment-list__submit"
          variant="primary"
          :loading="submitting"
          @click="onSubmit"
        >
          发送
        </EmberButton>
      </div>
    </div>

    <Dialog
      :id="dialogId"
      :visible="pendingDelete !== null"
      :pt="pt"
      :modal="true"
      :show-header="false"
      :draggable="false"
      :close-on-escape="true"
      :dismissable-mask="true"
      append-to="self"
      unstyled
      @update:visible="(visible: boolean) => !visible && cancelDelete()"
    >
      <h2 :id="`${dialogId}_header`" class="comment-list__dialog-title">删除这条评论?</h2>
      <p class="comment-list__dialog-body">{{ deleteHint }}确定删除这条评论?</p>
      <div class="comment-list__dialog-actions">
        <EmberButton
          class="comment-list__dialog-cancel"
          variant="secondary"
          block
          @click="cancelDelete"
        >
          取消
        </EmberButton>
        <EmberButton
          class="comment-list__dialog-confirm"
          variant="danger"
          block
          @click="confirmDelete"
        >
          删除
        </EmberButton>
      </div>
    </Dialog>
  </section>
</template>

<style scoped>
.comment-list {
  display: flex;
  flex-direction: column;
  gap: var(--space-16);
}
.comment-list__title {
  margin: 0;
  color: var(--color-text-primary);
  font-size: var(--font-size-subtitle);
  font-weight: var(--font-weight-semibold);
  line-height: var(--font-line-height-subtitle);
}
/* 空态用文本而不是插画:它在卡片里,插画会喧宾夺主(spec §5) */
.comment-list__empty {
  margin: 0;
  color: var(--color-text-secondary);
  font-size: var(--font-size-caption);
  line-height: var(--font-line-height-caption);
}
.comment-list__items {
  display: flex;
  flex-direction: column;
  gap: var(--space-16);
  margin: 0;
  padding: 0;
  list-style: none;
}
.comment-list__item {
  display: flex;
  gap: var(--space-12);
}
.comment-list__body {
  display: flex;
  flex-direction: column;
  gap: var(--space-4);
  min-width: 0;
}
.comment-list__name {
  color: var(--color-text-secondary);
  font-size: var(--font-size-caption);
  font-weight: var(--font-weight-semibold);
  line-height: var(--font-line-height-caption);
}
.comment-list__text {
  margin: 0;
  color: var(--color-text-primary);
  font-size: var(--font-size-body);
  line-height: var(--font-line-height-body);
}
.comment-list__at {
  color: var(--color-text-tertiary);
}
/* 行内动作是文字按钮:把它们从 16 的内边距收回成「紧贴文字」,否则一行两个按钮会撑开列表 */
.comment-list__actions {
  display: flex;
  align-items: center;
  gap: var(--space-8);
}
.comment-list__actions :deep(.ember-button) {
  height: auto;
  padding-inline: 0;
}
/* 删除:仍是文字按钮,但字色走 status.danger —— 「颜色之外还有动词」,§8.4 */
.comment-list__delete[data-danger] {
  color: var(--color-status-danger);
}
.comment-list__more {
  align-self: flex-start;
  height: auto;
  padding-inline: 0;
}
.comment-list__replies {
  display: flex;
  flex-direction: column;
  gap: var(--space-12);
  margin: var(--space-4) 0 0;
  padding: 0;
  list-style: none;
}
.comment-list__reply-item {
  display: flex;
  gap: var(--space-8);
}
.comment-list__form {
  display: flex;
  flex-direction: column;
  gap: var(--space-8);
}
.comment-list__form-row {
  display: flex;
  align-items: flex-start;
  gap: var(--space-12);
}
.comment-list__input {
  flex: 1;
}
.comment-list__submit {
  flex: none;
}
/* 「回复 @某人」提示条:surface.sunken 底 + caption 13 + 取消(x 图标) */
.comment-list__reply-hint {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--space-8);
  padding: var(--space-4) var(--space-8);
  border-radius: var(--radius-sm);
  background-color: var(--color-surface-sunken);
  color: var(--color-text-secondary);
  font-size: var(--font-size-caption);
  line-height: var(--font-line-height-caption);
}
.comment-list__cancel-reply {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: var(--size-icon-24);
  height: var(--size-icon-24);
  padding: 0;
  border: none;
  border-radius: var(--radius-pill);
  background-color: transparent;
  color: var(--color-text-tertiary);
  cursor: pointer;
  transition: color var(--ember-duration-fast) var(--ember-ease-fast);
}
.comment-list__cancel-reply:hover {
  color: var(--color-text-primary);
}
.comment-list__cancel-reply:focus-visible {
  outline: var(--ember-focus-ring-width) solid var(--color-brand-default);
  outline-offset: var(--ember-focus-ring-width);
}
/* 确认弹层:文案与动作与卡片里的删除弹层同一套口径 */
.comment-list__dialog-title {
  margin: 0;
  color: var(--color-text-primary);
  font-family: var(--font-family-display);
  font-size: var(--font-size-subtitle);
  font-weight: var(--font-weight-semibold);
  line-height: var(--font-line-height-subtitle);
}
.comment-list__dialog-body {
  margin: 0;
  color: var(--color-text-secondary);
  font-size: var(--font-size-body);
  line-height: var(--font-line-height-body);
}
.comment-list__dialog-actions {
  display: flex;
  gap: var(--space-12);
}
.comment-list__dialog-actions > * {
  flex: 1;
}
</style>
