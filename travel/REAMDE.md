# 旅游RAG

## 提示词
### 1.PRD
【核心目标】
生成一份关于旅游知识库的一份PRD（需求规格说明书）
【已知背景】
git仓库是G:\coder\git\project\rag-training\RAG-Training-Project
在里面新建的一个旅游RAG知识库的文件夹tracel，这是具体旅游RAG的文件夹
【具体要求】
在G:\coder\git\project\rag-training\RAG-Training-Project\travel里面生成一个旅游RAG知识库的PRD，
主要功能模块是：1.文档导入，2.检索对话

技术栈，前端轻量级Vue（几个页面，简单实现），后端fastapi，pdf处理：mineru，图片上传：Minio，向量数据库存储：milvus，向量化Bge-m3，重排序：bge-m3，历史数据，Mongodb，llm；qwen-flash，vml：最便宜的即可
### 2.概要设计总纲
【核心目标】
帮我针对旅游RAG知识库生成一个概要设计总纲。
【已知背景】
需求参考 PRD.md
【具体要求】
包含：
1  项目背景 
2  当前项目（旅游RAG知识库）与知识库项目的关系 
3  模块划分
4  分层架构图
5  数据存储与中间件
6  后端开发框架，目录结构约定
7  前端开发框架，目录结构约定
要求： 尽量少套话，说核心干货。保存在 doc\2_概要设计总纲
 
 【核心目标】
帮我针对旅游RAG知识库重新生成一个概要设计总纲。
【已知背景】
参考：doc\2_概要设计总纲
【具体要求】
我想加一个模块，优化和部署的，最好只显示评估的相关数据，可视化显示。
### 3.数据对象
【核心目标】
生成数据对象文档
【已知背景】
doc\PRD.md 和 doc\旅游RAG知识库概要设计总纲.md
【具体要求】
生成数据对象文档 包括
1 数据对象名称knowledge_group
2 核心字段： id,knowledge_group_name,knowledge_group_desc,is_default,faq_num,ku_num 
3 文件md格式保存在 doc\3_开发文档\1_知识组


### 4.知识组管理原型图
请利用pen.dev根据
1  doc\1_PRD\知识库智能体管理平台_PRD.md 
2  doc\2_概要设计总纲\知识库智能体管理平台_概要设计总纲.md
3  doc\3_开发文档\1_知识组\知识组数据对象.md
生成知识组管理的列表页和详情页页面的原型页
要求:
 1 页面用于pc端的管理平台
 2 使用若依框架的默认样式
 3 保存在doc\3_开发文档\1_知识组 目录下 ，知识组管理.pen

