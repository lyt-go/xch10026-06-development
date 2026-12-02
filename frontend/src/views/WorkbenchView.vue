<template>
  <section class="page" :data-module="meta.key">
    <header class="page-head">
      <div>
        <h2>{{ meta.name }}</h2>
        <p class="page-desc">{{ meta.desc }}</p>
      </div>
      <div class="page-actions">
        <button class="btn primary" data-testid="open-create" type="button" @click="openCreate">
          登记{{ meta.entity }}
        </button>
        <button class="btn" data-testid="export" type="button" @click="exportRows">
          导出{{ meta.name }}清单
        </button>
        <button v-if="showCrossFeatures" class="btn accent" data-testid="cross-chain" type="button" @click="loadCrossSummary">
          跨模块链路
        </button>
      </div>
    </header>

    <div class="stat-row">
      <article v-for="item in stats" :key="item.label" class="stat-card">
        <span class="stat-label">{{ item.label }}</span>
        <strong class="stat-value">{{ item.value }}</strong>
      </article>
    </div>

    <p class="status-legend">
      <span v-for="item in statusSummary" :key="item.status" class="legend-item">
        {{ item.status }}：{{ item.count }}
      </span>
    </p>

    <!-- 钻孔进度看板 (borehole_record 专属) -->
    <div v-if="meta.key === 'borehole_record'" class="dashboard-section">
      <h3>钻孔进度看板</h3>
      <div class="progress-board">
        <div v-for="(bh, idx) in boreholeProgress" :key="idx" class="progress-bar-row">
          <span class="bh-label">{{ bh.id }}</span>
          <div class="progress-track">
            <div class="progress-fill" :style="{ width: bh.pct + '%', backgroundColor: bh.color }"></div>
          </div>
          <span class="bh-status">{{ bh.status }}</span>
          <span class="bh-depth">{{ bh.depth }}m</span>
        </div>
      </div>
    </div>

    <!-- 地层可视化 (stratum_layer 专属) -->
    <div v-if="meta.key === 'stratum_layer'" class="dashboard-section">
      <h3>地层柱状可视化</h3>
      <div class="stratum-viz">
        <div v-for="(layer, idx) in stratumVisualData" :key="idx" class="stratum-bar"
             :style="{ height: layer.height + 'px', backgroundColor: layer.color }">
          <span class="stratum-name">{{ layer.name }}</span>
          <span class="stratum-depth">{{ layer.depth }}m</span>
        </div>
      </div>
    </div>

    <!-- 试验数据联动 (lab_test 专属) -->
    <div v-if="meta.key === 'lab_test'" class="dashboard-section">
      <h3>试验数据联动</h3>
      <div class="test-linkage">
        <div v-for="(test, idx) in testLinkageData" :key="idx" class="linkage-card">
          <div class="linkage-header">
            <strong>{{ test.id }}</strong>
            <span :class="'badge ' + test.statusClass">{{ test.status }}</span>
          </div>
          <div class="linkage-body">
            <span>样品: {{ test.sampleId }}</span>
            <span>项目: {{ test.project }}</span>
            <span v-if="test.result">结果: {{ test.result }}</span>
          </div>
        </div>
      </div>
    </div>

    <!-- 层界版本看板 (stratum_layer 专属) -->
    <div v-if="meta.key === 'stratum_layer'" class="dashboard-section">
      <h3>核准层界版本</h3>
      <div class="version-board">
        <div v-for="row in rows" :key="String(row.id)" class="version-row">
          <strong>{{ row['所属钻孔'] }} / {{ row['层序编号'] }}</strong>
          <span class="muted">当前层底 {{ row['层底深度'] }}m · 核准 v{{ row['当前核准版本号'] ?? 1 }}</span>
          <span v-for="v in row['层界版本'] ?? []" :key="v['版本号']"
                :class="['version-tag', v['核准状态'] === '复核中' ? 'review' : 'approved']">
            v{{ v['版本号'] }} {{ v['层底深度'] }}m（{{ v['核准状态'] }}）
          </span>
        </div>
      </div>
    </div>

    <!-- 送检层位回执看板 (layer_receipt 专属) -->
    <div v-if="meta.key === 'layer_receipt'" class="dashboard-section">
      <h3>送检层位核对看板</h3>
      <div class="receipt-board">
        <div v-for="row in rows" :key="String(row.id)" :class="['receipt-card', row.status]">
          <div class="receipt-head">
            <strong>{{ row['送检号'] }} · {{ row['样品编号'] }}</strong>
            <span :class="['receipt-badge', row.status]">{{ row.status }}</span>
          </div>
          <div class="receipt-body">
            <span>{{ row['取样钻孔'] }} / {{ row['取样深度'] }}m → {{ row['层序编号'] }}（{{ row['层位名称'] }}）</span>
            <span class="muted">分层 {{ row['分层范围'] }} · 依据 {{ row['层界版本'] }} · 核准界 {{ row['核准层界'] }}m</span>
            <span v-if="row['冲突区间']" class="conflict">须核对：{{ row['冲突区间'] }}</span>
          </div>
        </div>
      </div>
    </div>

    <!-- 跨模块链路摘要面板 -->
    <div v-if="crossSummary" class="dashboard-section cross-chain-panel">
      <h3>跨模块链路摘要</h3>
      <div class="chain-stats">
        <span class="chain-item">链路深度: {{ crossSummary.chain_depth }}</span>
        <span class="chain-item" :class="{ broken: !crossSummary.chain_valid }">
          {{ crossSummary.chain_valid ? '链路完整' : '链路断裂: ' + crossSummary.broken_at }}
        </span>
        <span class="chain-item">子记录: {{ crossSummary.children_count }}</span>
      </div>
      <div v-if="crossSummary.children_summary" class="children-list">
        <span v-for="(cnt, module) in crossSummary.children_summary" :key="module" class="child-tag">
          {{ module }}: {{ cnt }}
        </span>
      </div>
    </div>

    <form class="filter-bar" @submit.prevent="reload">
      <label v-for="field in filterFields" :key="field" class="filter-item">
        <span>{{ field }}</span>
        <input v-model="filters[field]" :data-testid="`filter-${field}`" :placeholder="`按${field}检索`" />
      </label>
      <button class="btn" data-testid="query" type="submit">查询</button>
      <button class="btn ghost" data-testid="reset" type="button" @click="resetFilters">重置条件</button>
    </form>

    <div class="table-scroll"><table class="data-table">
      <thead>
        <tr>
          <th v-for="column in meta.fields" :key="column">{{ column }}</th>
          <th>当前状态</th>
          <th>可执行动作</th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="row in rows" :key="String(row.id)" :data-testid="`row-${row.id}`" :data-status="String(row.status)"
            @click="rowClick(row)" class="clickable-row">
          <td v-for="column in meta.fields" :key="column">{{ row[column] ?? '—' }}</td>
          <td>
            <span :class="statusBadge(String(row.status))">{{ row.status }}</span>
            <span v-if="row.abnormal" class="abnormal-dot" title="异常标记">!</span>
          </td>
          <td class="row-actions">
            <button
              v-for="action in meta.actions"
              :key="action"
              class="link"
              type="button"
              :data-testid="`action-${row.id}-${action}`"
              @click.stop="runAction(action, row)"
            >
              {{ action }}
            </button>
          </td>
        </tr>
        <tr v-if="!rows.length">
          <td :colspan="meta.fields.length + 2" class="empty-state">
            暂无{{ meta.name }}数据，可先登记{{ meta.entity }}
          </td>
        </tr>
      </tbody>
    </table></div>

    <!-- 记录详情/联动弹窗 -->
    <div v-if="selectedRow" class="modal-backdrop" data-testid="detail-modal">
      <div class="modal wide-modal">
        <h3>{{ meta.entity }}详情 — {{ selectedRow[meta.fields[0]] }}</h3>
        <div class="detail-grid">
          <div v-for="field in meta.fields" :key="field" class="detail-field">
            <label>{{ field }}</label>
            <span>{{ selectedRow[field] || '—' }}</span>
          </div>
        </div>

        <!-- 地层记录：核准层界版本沿革 -->
        <div v-if="meta.key === 'stratum_layer' && selectedRow['层界版本']" class="detail-extra">
          <h4>核准层界版本</h4>
          <div v-for="v in selectedRow['层界版本']" :key="v['版本号']" class="version-line">
            <span :class="['version-tag', v['核准状态'] === '复核中' ? 'review' : 'approved']">
              v{{ v['版本号'] }} · {{ v['层底深度'] }}m · {{ v['核准状态'] }}
            </span>
            <span class="muted">{{ v['分层范围'] }} · {{ v['更正原因'] }}</span>
          </div>
        </div>

        <!-- 层位回执：冲突区间与关联试验 -->
        <div v-if="meta.key === 'layer_receipt'" class="detail-extra">
          <h4>层位依据</h4>
          <p v-if="selectedRow['冲突区间']" class="conflict">须核对区间：{{ selectedRow['冲突区间'] }}</p>
          <p class="muted">深度核对一致：{{ selectedRow['深度核对一致'] ? '是' : '否' }} ·
            关联试验：{{ asArray(selectedRow['关联试验编号']).join('、') || '—' }}</p>
        </div>

        <!-- 室内试验：层位状态与原始读数 -->
        <div v-if="meta.key === 'lab_test'" class="detail-extra">
          <h4>层位与原始读数</h4>
          <p class="muted">层位状态：{{ selectedRow['层位状态'] ?? '—' }} ·
            关联层位：{{ selectedRow['关联层序编号'] ?? '—' }}（{{ selectedRow['关联层界版本'] ?? '—' }}）</p>
          <p v-if="selectedRow['待核原因']" class="context-warn">待核原因：{{ selectedRow['待核原因'] }}</p>
          <ul v-if="asArray(selectedRow['原始读数记录']).length" class="reading-list">
            <li v-for="(r, i) in asArray(selectedRow['原始读数记录'])" :key="i">
              {{ r['读数'] }} <span class="muted">[{{ r['读数性质'] }} · {{ r['层位状态'] }}]</span>
            </li>
          </ul>
        </div>
        <div v-if="rowCrossChain" class="detail-chain">
          <h4>数据链路追溯</h4>
          <div class="chain-path">
            <span v-for="(node, idx) in rowCrossChain.chain" :key="idx" class="chain-node">
              {{ node.module }}
              <span v-if="idx < rowCrossChain.chain.length - 1" class="chain-arrow">&rarr;</span>
            </span>
          </div>
        </div>
        <button class="btn" type="button" @click="selectedRow = null; rowCrossChain = null">关闭</button>
      </div>
    </div>

    <div v-if="showCreate" class="modal-backdrop" data-testid="create-modal">
      <form class="modal" @submit.prevent="submitCreate">
        <h3>登记{{ meta.entity }}</h3>
        <label v-for="field in meta.fields" :key="field" class="create-field">
          <span>{{ field }}</span>
          <input v-model="createValues[field]" :data-testid="`create-${field}`" :required="meta.fields.slice(0, 3).includes(field)" />
        </label>
        <div class="page-actions">
          <button class="btn" type="button" @click="showCreate = false">取消</button>
          <button class="btn primary" data-testid="submit-create" type="submit" :disabled="creating">
            {{ creating ? '提交中…' : '确认登记' }}
          </button>
        </div>
      </form>
    </div>

    <!-- 带参动作弹窗：层界更正 / 开始试验 等 -->
    <div v-if="actionDialog" class="modal-backdrop" data-testid="action-modal">
      <form class="modal" @submit.prevent="submitAction(actionDialog.row, actionDialog.action, actionDialog.values)">
        <h3>{{ actionDialog.action }} — {{ actionDialog.row[meta.fields[0]] }}</h3>

        <div v-if="meta.key === 'lab_test' && layerContext" class="context-panel">
          <p v-if="layerContext.under_review" class="context-warn">
            本孔层界复核中，须核对区间：{{ layerContext.review_interval?.['须核对区间'] ?? '待定位' }}
          </p>
          <p v-if="layerContext.receipt" class="muted">
            当前回执：{{ layerContext.receipt['送检号'] }} / {{ layerContext.receipt['层序编号'] }}
            （{{ layerContext.receipt_status }}）
          </p>
          <p v-else class="muted">该样品暂无送检层位回执，默认保持封样等待。</p>
        </div>

        <label v-for="f in actionDialog.fields" :key="f.field" class="create-field">
          <span>{{ f.label }}<em v-if="f.required"> *</em></span>
          <select v-if="f.options" v-model="actionDialog.values[f.field]"
                  :data-testid="`action-${f.field}`" :required="f.required">
            <option value="" disabled>请选择</option>
            <option v-for="opt in f.options" :key="opt" :value="opt">{{ opt }}</option>
          </select>
          <input v-else v-model="actionDialog.values[f.field]"
                 :data-testid="`action-${f.field}`" :required="f.required" />
        </label>

        <p v-if="meta.key === 'lab_test'" class="form-hint">
          先开机存读数：保存原始读数并独立标记「层位待确认」，不形成正式分层结果；
          保持封样等待：保留同一委托与待核原因，等第一层回执确认后再开。
        </p>

        <div class="page-actions">
          <button class="btn" type="button" @click="cancelActionDialog">取消</button>
          <button class="btn primary" data-testid="submit-action" type="submit">确认执行</button>
        </div>
      </form>
    </div>

    <footer class="page-foot">
      <span>共 {{ total }} 条{{ meta.name }}记录</span>
      <span v-if="errorMessage" class="error-text">{{ errorMessage }}</span>
    </footer>
  </section>
</template>

<script setup lang="ts">
import { toRef } from 'vue'
import { useWorkbench } from '@/composables/useWorkbench'

const props = defineProps<{ moduleKey: string }>()
const moduleKeyRef = toRef(props, 'moduleKey')

const {
  meta, rows, total, errorMessage, filters, filterFields,
  showCreate, creating, createValues, showCrossFeatures,
  crossSummary, selectedRow, rowCrossChain,
  actionDialog, layerContext,
  stats, statusSummary, boreholeProgress, stratumVisualData,
  testLinkageData, statusBadge,
  resetFilters, exportRows, openCreate, submitCreate,
  runAction, submitAction, cancelActionDialog,
  loadCrossSummary, rowClick, reload,
} = useWorkbench(moduleKeyRef)

function asArray(value: unknown): any[] {
  return Array.isArray(value) ? value : []
}
</script>

<style scoped>
.dashboard-section {
  margin: 12px 0;
  padding: 12px 16px;
  background: var(--card-bg, #f8fafc);
  border: 1px solid var(--border-color, #e2e8f0);
  border-radius: 8px;
}
.progress-board { display: flex; flex-direction: column; gap: 8px; }
.progress-bar-row { display: flex; align-items: center; gap: 10px; }
.bh-label { min-width: 90px; font-weight: 600; font-size: 13px; }
.progress-track { flex: 1; height: 10px; background: #e5e7eb; border-radius: 5px; overflow: hidden; }
.progress-fill { height: 100%; border-radius: 5px; transition: width 0.4s; }
.bh-status { min-width: 70px; font-size: 12px; color: #6b7280; }
.bh-depth { min-width: 50px; font-size: 12px; color: #374151; text-align: right; }

.stratum-viz { display: flex; flex-direction: column-reverse; border-left: 2px solid #374151; border-bottom: 2px solid #374151; min-height: 200px; padding: 0 8px; }
.stratum-bar { display: flex; flex-direction: column; justify-content: center; align-items: center; border: 1px solid rgba(0,0,0,0.15); border-radius: 3px 3px 0 0; min-width: 120px; transition: all 0.2s; }
.stratum-bar:hover { opacity: 0.85; transform: scaleX(1.05); }
.stratum-name { font-size: 12px; font-weight: 600; color: #1f2937; }
.stratum-depth { font-size: 11px; color: #4b5563; }

.test-linkage { display: grid; grid-template-columns: repeat(auto-fill, minmax(220px, 1fr)); gap: 8px; }
.linkage-card { padding: 10px; background: #fff; border: 1px solid #e5e7eb; border-radius: 6px; }
.linkage-header { display: flex; justify-content: space-between; align-items: center; margin-bottom: 6px; }
.linkage-body { display: flex; flex-direction: column; gap: 3px; font-size: 12px; color: #6b7280; }
.badge { padding: 1px 8px; border-radius: 10px; font-size: 11px; font-weight: 600; }
.badge.done { background: #dcfce7; color: #166534; }
.badge.in-progress { background: #dbeafe; color: #1e40af; }
.badge.pending { background: #fef3c7; color: #92400e; }

.cross-chain-panel { background: #f0fdf4; border-color: #bbf7d0; }
.chain-stats { display: flex; gap: 16px; flex-wrap: wrap; }
.chain-item { font-size: 13px; color: #374151; }
.chain-item.broken { color: #dc2626; font-weight: 600; }
.children-list { margin-top: 8px; display: flex; gap: 6px; flex-wrap: wrap; }
.child-tag { padding: 2px 8px; background: #dbeafe; border-radius: 10px; font-size: 11px; color: #1e40af; }

.wide-modal { max-width: 640px; }
.detail-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 8px; margin: 12px 0; }
.detail-field { display: flex; flex-direction: column; }
.detail-field label { font-size: 11px; color: #9ca3af; }
.detail-field span { font-size: 14px; color: #1f2937; }
.detail-chain { margin: 12px 0; padding: 10px; background: #f0fdf4; border-radius: 6px; }
.chain-path { display: flex; align-items: center; flex-wrap: wrap; gap: 4px; }
.chain-node { font-size: 12px; padding: 2px 6px; background: #dbeafe; border-radius: 4px; color: #1e40af; }
.chain-arrow { color: #9ca3af; margin: 0 2px; }

.clickable-row { cursor: pointer; }
.clickable-row:hover { background: #f0fdf4; }

.abnormal-dot { display: inline-block; width: 8px; height: 8px; background: #ef4444; border-radius: 50%; margin-left: 6px; vertical-align: middle; }

.badge-pending { color: #92400e; font-weight: 600; }
.badge-active { color: #1e40af; font-weight: 600; }
.badge-progress { color: #047857; font-weight: 600; }
.badge-done { color: #6b7280; }

/* 层界版本与回执看板 */
.version-board, .receipt-board { display: flex; flex-direction: column; gap: 8px; }
.version-row, .receipt-card { padding: 8px 12px; background: #fff; border: 1px solid #e5e7eb; border-radius: 6px; display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
.version-tag { padding: 2px 8px; border-radius: 10px; font-size: 11px; font-weight: 600; }
.version-tag.approved { background: #dcfce7; color: #166534; }
.version-tag.review { background: #fef3c7; color: #92400e; }
.receipt-card.层位冲突 { border-color: #fca5a5; background: #fef2f2; }
.receipt-card.已失效 { opacity: 0.6; }
.receipt-head { display: flex; align-items: center; gap: 8px; min-width: 220px; }
.receipt-badge { padding: 1px 8px; border-radius: 10px; font-size: 11px; font-weight: 600; background: #e0e7ff; color: #3730a3; }
.receipt-badge.层位冲突 { background: #fee2e2; color: #991b1b; }
.receipt-badge.已确认 { background: #dcfce7; color: #166534; }
.receipt-badge.已失效 { background: #f3f4f6; color: #6b7280; }
.receipt-body { display: flex; flex-direction: column; gap: 2px; font-size: 12px; color: #4b5563; }
.muted { color: #9ca3af; font-size: 12px; }
.conflict, .context-warn { color: #b91c1c; font-weight: 600; font-size: 12px; }
.context-panel { padding: 10px 12px; background: #fffbeb; border: 1px solid #fde68a; border-radius: 6px; margin-bottom: 10px; }
.form-hint { font-size: 11px; color: #92400e; background: #fffbeb; padding: 8px; border-radius: 6px; }
.detail-extra { margin: 10px 0; padding: 10px; background: #f8fafc; border-radius: 6px; }
.version-line { display: flex; gap: 8px; align-items: center; padding: 3px 0; flex-wrap: wrap; }
.reading-list { margin: 6px 0 0; padding-left: 18px; font-size: 13px; color: #1f2937; }
.create-field em { color: #dc2626; font-style: normal; }
</style>