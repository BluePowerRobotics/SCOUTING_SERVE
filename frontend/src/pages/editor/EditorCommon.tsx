import { Link } from 'react-router-dom';
import { PageShell } from '../../components/PageShell';

/** `/editor/edit/:formType` 等页面只接受 on_field / off_field；其他值提示并回编辑器首页。 */
export function InvalidEditorFormTypePage({ action }: { action: string }) {
  return (
    <PageShell title="表单编辑器" backTo="/editor">
      <section className="card" data-testid="editor-invalid-form-type">
        <h2>未知的表单类型</h2>
        <p>表单编辑器只支持 on_field（赛中观察）与 off_field（赛前观察），无法{action}这张表。</p>
        <p className="field-hint">请从编辑器首页的 5 个入口进入；接口与路由的 form_type 是契约固定值。</p>
        <div style={{ marginTop: 12 }}>
          <Link className="btn btn-primary" to="/editor">
            回到编辑器首页
          </Link>
        </div>
      </section>
    </PageShell>
  );
}
