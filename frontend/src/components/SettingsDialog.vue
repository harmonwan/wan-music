<template>
  <a-drawer
    :open="drawerVisible"
    @update:open="handleOpenChange"
    title="设置"
    placement="right"
    :width="420"
    :destroy-on-close="false"
    class="settings-drawer"
  >
    <div class="settings-content">
      <!-- 音质设置 -->
      <div class="setting-section">
        <div class="section-title">音质设置</div>
        <a-form :model="settings" layout="horizontal" class="settings-form">
          <a-form-item label="默认音质">
            <a-select
              v-model:value="settings.selectedQuality"
              @change="handleSave"
              :style="{ width: '200px' }"
            >
              <a-select-option
                v-for="option in qualityOptions"
                :key="option.value"
                :value="option.value"
              >
                {{ option.label }}
              </a-select-option>
            </a-select>
            <div class="form-item-hint">
              <a-tag color="blue" bordered>解析和下载时使用的默认音质（按平台支持自动降级）</a-tag>
            </div>
          </a-form-item>
        </a-form>
      </div>

      <!-- 下载设置 -->
      <div class="setting-section">
        <div class="section-title">下载配置</div>
        <a-form :model="settings" layout="horizontal" class="settings-form">
          <a-form-item label="文件命名格式">
            <a-select
              v-model:value="settings.filenameFormat"
              @change="handleSave"
              :style="{ width: '200px' }"
            >
              <a-select-option
                v-for="option in filenameOptions"
                :key="option.value"
                :value="option.value"
              >
                {{ option.label }}
              </a-select-option>
            </a-select>
            <div class="form-item-hint">
              <a-tag color="blue" bordered>
                示例：{{ currentFilenameExample }}
              </a-tag>
            </div>
          </a-form-item>

          <a-form-item label="自动写入元数据">
            <a-switch
              v-model:checked="settings.writeMetadata"
              @change="handleSave"
            />
            <div class="form-item-hint">
              <a-tag color="blue" bordered>写入歌曲名、歌手、专辑、封面、歌词等信息</a-tag>
            </div>
          </a-form-item>
        </a-form>
      </div>
    </div>

    <!-- 底部：关闭按钮（与下载队列抽屉一致） -->
    <template #footer>
      <div class="drawer-footer">
        <a-button @click="handleClose">关闭</a-button>
      </div>
    </template>
  </a-drawer>
</template>

<script setup>
import { computed, ref } from 'vue'
import { message } from 'ant-design-vue'

import {
  settings,
  saveSettings,
  getQualities,
  getFilenameFormats,
  getFilenameFormatExample,
} from '../utils.js'

const emit = defineEmits(['update:open'])

// 音质下拉选项（来源：后端 /config）
const qualityOptions = computed(() => {
  const list = getQualities() || []
  return list.map(q => ({
    value: q.value,
    label: q.label,
  }))
})

// 文件命名格式下拉选项
const filenameOptions = computed(() => {
  return getFilenameFormats() || []
})

// 当前命名格式的示例
const currentFilenameExample = computed(() => {
  return getFilenameFormatExample(settings.filenameFormat) || settings.filenameFormat
})

const props = defineProps({
  open: {
    type: Boolean,
    default: false
  }
})

const drawerVisible = computed({
  get: () => props.open,
  set: (value) => emit('update:open', value)
})

const handleSave = () => {
  saveSettings()
  message.success('设置已保存')
}

const handleClose = () => {
  saveSettings()
  drawerVisible.value = false
}

const handleOpenChange = (value) => {
  if (!value) {
    saveSettings()
  }
  emit('update:open', value)
}
</script>

<style scoped>
.settings-drawer :deep(.ant-drawer-body) {
  padding: 16px;
  display: flex;
  flex-direction: column;
}

.settings-content {
  flex: 1;
  overflow-y: auto;
}

.settings-content::-webkit-scrollbar {
  display: none;
}

.settings-content {
  -ms-overflow-style: none;
  scrollbar-width: none;
}

.setting-section {
  margin-bottom: 24px;
}

.setting-section:last-child {
  margin-bottom: 0;
}

.section-title {
  display: flex;
  align-items: center;
  font-size: 16px;
  font-weight: 600;
  color: var(--color-on-surface);
  margin-bottom: 16px;
  padding-bottom: 12px;
  border-bottom: 1px solid var(--color-border-subtle, #e5e7eb);
}

.settings-form {
  padding: 0;
}

.settings-form :deep(.ant-form-item) {
  margin-bottom: 16px;
  padding-left: 0 !important;
}

.settings-form :deep(.ant-form-item:last-child) {
  margin-bottom: 0;
}

.settings-form :deep(.ant-col) {
  padding-left: 0 !important;
}

.settings-form :deep(.ant-form-item-label) {
  padding-left: 0 !important;
}

.form-item-hint {
  margin-top: 4px;
}

.form-item-hint :deep(.ant-tag) {
  font-size: 12px;
  background: transparent !important;
  border: none !important;
  padding: 0 !important;
  color: var(--color-on-surface-variant);
}

.subsection-title {
  font-size: 14px;
  font-weight: 500;
  color: var(--color-on-surface-variant);
  margin-bottom: 12px;
  padding-left: 4px;
}

.drawer-footer {
  display: flex;
  justify-content: flex-end;
}
</style>