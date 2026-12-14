"""Independent ATS-style score: share of JD hard-skill/requirement terms (fixed vocabulary) found in the submitted resume text."""
import json, glob, re, os, sys, pymupdf
# term -> list of regex alternatives (all matched case-insensitively, word-bounded)
V = {
 'Python':['python'],'SQL':[r'sql'],'R':[r'\bR\b(?! ?&)'],'Java':[r'java(?!script)'],'Scala':['scala'],'C++':[r'c\+\+'],'Go':[r'\bgolang\b',r'\bGo\b(?= |,)'],'TypeScript':['typescript'],'JavaScript':['javascript'],'Rust':['rust'],
 'Spark':['spark','pyspark'],'Databricks':['databricks'],'Airflow':['airflow'],'dbt':[r'\bdbt\b'],'Snowflake':['snowflake'],'Kafka':['kafka'],'Hadoop':['hadoop'],'BigQuery':['bigquery'],
 'AWS':[r'\baws\b','amazon web services'],'GCP':[r'\bgcp\b','google cloud'],'Azure':['azure'],'SageMaker':['sagemaker'],'Bedrock':['bedrock'],'Vertex AI':['vertex'],
 'Docker':['docker'],'Kubernetes':['kubernetes',r'\bk8s\b'],'Terraform':['terraform'],'CI/CD':[r'ci/cd','continuous integration'],'Git':[r'\bgit\b','github'],
 'PyTorch':['pytorch'],'TensorFlow':['tensorflow'],'JAX':[r'\bjax\b'],'scikit-learn':['scikit','sklearn'],'XGBoost':['xgboost','lightgbm'],'Hugging Face':['hugging ?face'],
 'MLflow':['mlflow'],'Kubeflow':['kubeflow'],'Ray':[r'\bray\b'],'vLLM':['vllm'],'Triton':['triton'],'CUDA':['cuda'],'ONNX':['onnx'],
 'LLM':[r'\bllms?\b','large language model'],'GenAI':['generative ai','genai','gen ai'],'RAG':[r'\brag\b','retrieval[- ]augmented'],'Vector DB':['vector (database|db|store|search)','pinecone','weaviate','faiss','pgvector'],
 'Prompt engineering':['prompt engineering','prompting'],'Fine-tuning':['fine[- ]?tun'],'RLHF/RL':['rlhf','reinforcement learning'],'Agents':[r'\bagents?\b','agentic'],'LangChain':['langchain'],'LangGraph':['langgraph'],'MCP':[r'\bmcp\b','model context protocol'],
 'OpenAI/Anthropic APIs':['openai','anthropic','claude',r'\bgpt'],'Evaluation':[r'\bevals?\b','evaluation'],'Hallucination':['hallucinat'],'Embeddings':['embedding'],
 'NLP':[r'\bnlp\b','natural language'],'Computer vision':['computer vision',r'\bcv\b'],'Speech/Voice':['speech','voice',r'\basr\b'],'Multimodal':['multimodal','multi-modal'],
 'Recommendation':['recommend','recsys'],'Search/Ranking':['ranking','search relevance','information retrieval'],'Personalization':['personaliz'],'Forecasting':['forecast','time[- ]series'],
 'Causal inference':['causal'],'A/B testing':[r'a/b test','experimentation','experiment design'],'Statistics':['statistic'],'Optimization':['optimization'],'Anomaly detection':['anomal'],'Fraud/Risk':['fraud','risk model'],
 'Deep learning':['deep learning','neural network'],'Machine learning':['machine learning',r'\bml\b'],'MLOps':['mlops','ml ops'],'Model deployment':['deploy'],'Monitoring':['monitoring','observability'],
 'Distributed systems':['distributed (system|comput|training)'],'Microservices':['microservice'],'REST APIs':[r'rest(ful)? api',r'\bapis?\b'],'FastAPI':['fastapi'],'GraphQL':['graphql'],
 'Data pipelines':['data pipeline','etl','pipelines'],'Real-time':['real[- ]time','streaming'],'Scalability':['scalab','at scale'],
 'Mentorship':['mentor'],'Cross-functional':['cross[- ]functional'],'Leadership':['technical leadership',r'\blead(ing)? (a |the )?team'],'Stakeholders':['stakeholder'],
}
RX = {k:[re.compile(r'(?i)'+(p if p.startswith(r'\b') or not re.match(r'^[A-Za-z]',p) else r'\b'+p)) for p in v] for k,v in V.items()}
RX['Go']=[re.compile(r'Golang|(?<![\w])Go(?=[,/)]| and | or )|\(Go\)')]
RX['Recommendation']=[re.compile(r'(?i)recommend(ation|er)s? (system|engine|model)|recsys|recommender')]
RX['Speech/Voice']=[re.compile(r'(?i)speech (recognition|model|synthesis)|voice (ai|agent|model|bot)|asr|text[- ]to[- ]speech|tts')]
RX['Leadership']=[re.compile(r'(?i)technical leadership|tech lead|lead (a |the )?team|people manag')]
RX['R']=[re.compile(r'(?<![\w&])R(?![\w&\-+/])(?=[ ,)/])')]  # case-sensitive bare R
def terms(t): return {k for k,ps in RX.items() if any(p.search(t) for p in ps)}
def pdftext(p): return re.sub(r'\s+', ' ', ' '.join(pg.get_text() for pg in pymupdf.open(p)))
def score(jd, pdf):
    J=terms(jd); R=terms(pdftext(pdf)); hit=J&R
    return (round(100*len(hit)/len(J)) if J else None), sorted(J-R), len(J)
if __name__=='__main__':
    jobs=json.load(open(sys.argv[1],encoding='utf-8'))
    out=[]
    for j in jobs:
        if not j.get('pdf') or not os.path.exists(j['pdf']): out.append({**j,'own_ats':None,'missing':'no resume'}); continue
        s,miss,nj=score(j['jd'],j['pdf']); out.append({'company':j['company'],'title':j['title'],'own_ats':s,'n_terms':nj,'missing':miss})
        print(f"{j['company'][:22]:22} {j['title'][:45]:45} {s}%  ({nj} JD terms) missing: {', '.join(miss)}")
    json.dump(out,open(sys.argv[2],'w',encoding='utf-8'),indent=1,ensure_ascii=False)
