import { useMemo } from 'react';
import { Link, useParams } from 'react-router-dom';
import { PageShell } from '../../components/PageShell';
import { ErrorBlock, LoadingBlock } from '../../components/StateBlocks';
import { EDITOR_FORM_FALLBACK_LABEL, isEditorFormType } from '../../lib/editor';
import { loadEditorDraft } from '../../lib/editorDraft';
import { useForms } from '../../state/forms';
import { FormPage } from '../FormPage';
import { InvalidEditorFormTypePage } from './EditorCommon';

/**
 * 预览页（docs/29 §4.3）：界面复用 FormPage（题卡、分区、更多折叠、extras、进度条、校验、清空本表），
 * 有本地编辑器草稿用草稿 fields，否则用已发布 fields；顶部预览横幅与 dry-run 测试提交由 FormPage 的 preview 模式实现。
 * 预览绝不上传图片、不调用真实答卷接口。
 */
export function EditorPreviewPage() {
  const { formType } = useParams();
  if (!isEditorFormType(formType)) {
    return <InvalidEditorFormTypePage action="预览" />;
  }
  return <EditorPreviewPageInner key={formType} formType={formType} />;
}

function EditorPreviewPageInner({ formType }: { formType: 'on_field' | 'off_field' }) {
  const { data: formsData, loading, error, reload } = useForms();
  const published = formsData?.forms?.[formType] ?? null;
  const draft = useMemo(() => loadEditorDraft(formType), [formType]);

  const preview = useMemo(() => {
    if (!published) return null;
    return {
      formDef: published,
      fields: draft ? draft.fields : (published.fields ?? []),
      source: draft ? ('draft' as const) : ('published' as const),
    };
  }, [published, draft]);

  const fallbackLabel = EDITOR_FORM_FALLBACK_LABEL[formType];

  if (!published || !preview) {
    return (
      <PageShell title={`预览 · ${fallbackLabel}`} backTo="/editor">
        {loading ? <LoadingBlock text="正在加载已发布表单…" /> : null}
        {error ? <ErrorBlock message={error} onRetry={reload} /> : null}
        {!loading && !error ? (
          <ErrorBlock
            message="服务器没有返回这张表单的配置，请联系管理员检查 backend/config/forms.json。"
            onRetry={reload}
          />
        ) : null}
        <Link className="btn btn-secondary" to="/editor">
          返回编辑器首页
        </Link>
      </PageShell>
    );
  }

  return <FormPage formType={formType} preview={preview} />;
}
