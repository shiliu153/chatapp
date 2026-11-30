<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { parseApiError } from '@/api/error'
import EmberChip from '@/components/ember/EmberChip.vue'
import { useProfileStore } from '@/stores/profile'

/**
 * 兴趣标签多选(W-5.5a page spec §3.2):**props / emits 与旧 `TagPicker` 一一对应**
 * (`modelValue: number[]` + `update:modelValue`),只换内部视觉。
 *
 * 视觉:选中 = `EmberChip` 的 `brand.default` 实底 + `brand.on` 字(spec §8.3「Chip」),
 * 未选 = `surface.sunken` + `text.secondary`;每枚 44 高 = Web 触控下限(§8.4)。
 *
 * 两处与 page spec §3.2 原文的差异,口径写在实现里免得下一个人以为是漏做:
 * 1. **没有分组标题 / 「展开全部」折叠**:标签池是后端给的**扁平 12 条**静态数据
 *    (users.md §2.3,`GET /users/tags` 只有 `id / name / icon`),没有分组字段可依;
 *    后端与 App(`TagSelector`)也都是纯流式排布,自己造分组等于新增业务概念。
 * 2. **没有「超上限禁用」**:提交口径里标签数量**没有上限**(`users/serializers.py`
 *    的 `validate_tag_ids` 只校验 id 存在,重复 id 去重),点满整池也就 12 个。
 *    组件保留 `EmberChip` 的 disabled 形态,等后端真加上限那一单再接线。
 */
const props = defineProps<{ modelValue: number[] }>()
const emit = defineEmits<{ 'update:modelValue': [value: number[]] }>()

const store = useProfileStore()
/** 标签池拉取失败:说明原因,不让用户对着一个空块猜(不抛到页面) */
const error = ref('')

onMounted(async () => {
  try {
    await store.loadTags()
  } catch (e) {
    error.value = parseApiError(e).message
  }
})

function toggle(id: number) {
  const next = props.modelValue.includes(id)
    ? props.modelValue.filter((x) => x !== id)
    : [...props.modelValue, id]
  emit('update:modelValue', next)
}
</script>

<template>
  <div class="ember-tag-picker" role="group" aria-label="兴趣标签">
    <EmberChip
      v-for="tag in store.tags"
      :key="tag.id"
      :selected="props.modelValue.includes(tag.id)"
      @click="toggle(tag.id)"
    >
      {{ tag.name }}
    </EmberChip>
    <p v-if="error" class="ember-tag-picker__error">{{ error }}</p>
  </div>
</template>
