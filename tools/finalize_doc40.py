import re
src = r'D:\NET\ai\media-service\docs\_drafts\A_provenance.md'
dst = r'D:\NET\ai\media-service\docs\40_后台接口溯源与算法实现盘点.md'
t = open(src, encoding='utf-8').read()
t = t.replace('# A · 后台接口溯源 + 算法实现盘点（草稿）',
              '# 40 · 后台接口溯源 + 算法实现盘点')
t = t.replace('（草稿）', '')
# 加一行指向 docs/41 的导航
t = t.replace('> 本文是**溯源文档**，不重复推导协议内容。',
              '> 与本文配套的是 **`docs/41_视频接口全集与客户端重写指南.md`**：40 讲“结论从哪个 smali 来”，\n> 41 讲“这些视频接口怎么用、怎么据此重写一个客户端”。\n>\n> 本文是**溯源文档**，不重复推导协议内容。')
open(dst, 'w', encoding='utf-8').write(t)
print('written', dst, 'lines', t.count('\n') + 1)
print('草稿 left:', t.count('草稿'))
