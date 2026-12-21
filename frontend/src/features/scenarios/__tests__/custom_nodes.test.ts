import { describe, expect, it, vi } from 'vitest'
import type { ApiClient } from '../../../shell'
import { createScenariosApi } from '../api'

function createMockClient() {
  const client = {
    get: vi.fn(),
    list: vi.fn(),
    post: vi.fn(),
    put: vi.fn(),
    patch: vi.fn(),
    delete: vi.fn(),
  }
  return client as unknown as ApiClient & {
    get: ReturnType<typeof vi.fn>
    list: ReturnType<typeof vi.fn>
    post: ReturnType<typeof vi.fn>
  }
}

describe('Custom Nodes & In-OS Customization API client', () => {
  it('lists custom nodes with optional mode filter', async () => {
    const client = createMockClient()
    client.list.mockResolvedValue({ items: [], total: 0, limit: 100, offset: 0, count: 0 })
    const api = createScenariosApi(client)

    await api.listCustomNodes({ mode: 'ai_agent', category: 'security' })
    expect(client.list).toHaveBeenCalledWith('/custom-nodes', {
      mode: 'ai_agent',
      category: 'security',
    })
  })

  it('validates Option 1 pre-script and creates a Pre-Script custom node', async () => {
    const client = createMockClient()
    client.post
      .mockResolvedValueOnce({
        ok: true,
        os_family: 'linux',
        interpreter: 'bash',
        script_digest: 'sha256:abc',
        line_count: 2,
        byte_length: 42,
        findings: [],
      })
      .mockResolvedValueOnce({
        id: 'ndf_1',
        definition_id: 'web-prescript',
        os_customization: { mode: 'pre_script', os_family: 'linux', interpreter: 'bash' },
      })

    const api = createScenariosApi(client)
    const validation = await api.validatePreScript({
      os_family: 'linux',
      interpreter: 'bash',
      script: 'apt-get install -y nginx\nsystemctl enable --now nginx',
    })
    expect(validation.ok).toBe(true)

    const created = await api.createCustomNode({
      definition_id: 'web-prescript',
      display_name: 'Web Pre-Script',
      category: 'compute',
      kind: 'vm',
      base_image: 'ubuntu-22.04-lts',
      os_family: 'linux',
      vcpu: 2,
      memory_mb: 2048,
      storage_gb: 20,
      customization_mode: 'pre_script',
      pre_script: {
        interpreter: 'bash',
        script: 'apt-get install -y nginx\nsystemctl enable --now nginx',
      },
      submit_for_review: true,
    })
    expect(created.definition_id).toBe('web-prescript')
    expect(client.post).toHaveBeenCalledWith('/custom-nodes/validate-script', expect.any(Object))
    expect(client.post).toHaveBeenCalledWith('/custom-nodes', expect.objectContaining({
      customization_mode: 'pre_script',
    }))
  })

  it('previews Option 2 AI Agent plan and runs dry-run simulation', async () => {
    const client = createMockClient()
    client.post
      .mockResolvedValueOnce({
        os_family: 'linux',
        provider_mode: 'deterministic',
        model_used: 'cyberrange-os-agent-v1',
        plan_digest: 'sha256:plan1',
        steps: [{ step_id: 'install_packages', order: 1, title: 'Install nginx' }],
      })
      .mockResolvedValueOnce({
        execution_id: 'run_sim1',
        status: 'succeeded',
        mode: 'ai_agent',
        steps: [],
        ai_turns: [],
      })

    const api = createScenariosApi(client)
    const plan = await api.previewAiPlan({
      os_family: 'linux',
      instruction: 'Install nginx and allow port 8080',
      allowed_capabilities: ['packages', 'services', 'firewall'],
    })
    expect(plan.steps).toHaveLength(1)

    const report = await api.simulateCustomNode('ndf_ai1', 'sim-sensor')
    expect(report.status).toBe('succeeded')
    expect(client.post).toHaveBeenCalledWith('/custom-nodes/ai-plan-preview', expect.any(Object))
    expect(client.post).toHaveBeenCalledWith('/custom-nodes/ndf_ai1/simulate-run', {
      node_name: 'sim-sensor',
    })
  })
})
