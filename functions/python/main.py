from firebase_functions import firestore_fn, https_fn, scheduler_fn, options
from firebase_admin import initialize_app, firestore, storage, auth
import google.cloud.firestore
import requests, json
from datetime import datetime, timedelta, timezone
from openai import OpenAI, OpenAIError
import base64
import random
import time
import re
import statistics

# Initialize Firebase Admin SDK
app = initialize_app()

###################################
#        Utility functions        #
###################################

### Verify Firebase Token ###
def verify_firebase_token(req: https_fn.Request):
    id_token = req.headers.get("Authorization", "").replace("Bearer ", "")
    print(f"Received token: {id_token}")

    try:
        decoded_token = auth.verify_id_token(id_token)
        print(f"Decoded token: {decoded_token}")
        return decoded_token["uid"]
    except Exception as e:
        print(f"Token verification failed: {e}")
        return None
    
### Calculate average from array
def calc_avg_count_from_array(category, arr_values, last_counts, last_avgs):
    prev_count = last_counts[category]
    prev_avg = last_avgs[category]
    new_items_count = len(arr_values)
    total_sum = sum(float(v) for v in arr_values)
    new_count = prev_count + new_items_count
    if new_count > 0:
        new_avg = round((prev_avg * prev_count + total_sum) / new_count, 2)
    else:
        new_avg = 0.0
    return new_avg, new_count

### Add a new item to list and remove the oldest one
def append_limit_item(data, value, maxlen=7):
    data.append(value)
    if len(data) > maxlen:
        data.pop(0)
    return data

def append_limit_item(data, value, maxlen=7):
    # If value is a list, append items individually (no nested arrays)
    if isinstance(value, list):
        for v in value:
            data.append(v)
            if len(data) > maxlen:
                data.pop(0)
    else:
        data.append(value)
        if len(data) > maxlen:
            data.pop(0)
    return data
    

###################################
#     Template API Endpoints      #
###################################

### Template API Endpoint ###
@https_fn.on_request(region="asia-southeast1")
def templateAPI(req: https_fn.Request) -> https_fn.Response:

    firestore_client: firestore.Client = firestore.client()
    keys_data = firestore_client.collection("configs").document("v1").get().to_dict()
    openai_key = keys_data['progress_key']
    openai_model = keys_data['progress_model']

    # Step 1: Verify Firebase Token
    uid = verify_firebase_token(req)
    if not uid:
        return https_fn.Response(status=401, response="Unauthorized")

    try:
        # Step 2: Initialize Firestore client
        firestore_client: firestore.Client = firestore.client()

        # Step 3: Fetch user data
        user_ref = firestore_client.collection("users").document(uid)
        user_data = user_ref.get().to_dict()
        if not user_data or "openai_key" not in user_data:
            return https_fn.Response(
                status=400,
                response=json.dumps({"error": "Missing OpenAI API key"}),
                content_type="application/json"
            )

        # Step 4: Fetch latest job preference
        job_pref_docs = user_ref.collection("job_preferences").order_by("created_at", direction=firestore.Query.DESCENDING).limit(1).get()
        if not job_pref_docs:
            return https_fn.Response(
                status=404,
                response=json.dumps({"error": "No job preferences found"}),
                content_type="application/json"
            )
        job_pref = job_pref_docs[0].to_dict()

    except Exception as e:
        return https_fn.Response(
            status=500,
            response=json.dumps({"error": "Firestore retrieval error", "details": str(e)}),
            content_type="application/json"
        )
    
    # Step 5: Generate Interview Question via OpenAI
    try:
        parsed_job_pref = ', '.join(f"{k}: {v}" for k, v in job_pref.items())
        input_text = f"Create a job interview question using the following job preference: {parsed_job_pref}"

        openai_client = OpenAI(api_key=openai_key)
        ai_response = openai_client.responses.create(
            model=openai_model,
            input=input_text
        )
        output_text = ai_response.output_text

    except OpenAIError as e:
        return https_fn.Response(
            status=500,
            response=json.dumps({"error": "OpenAI API error", "details": str(e)}),
            content_type="application/json"
        )

    # Step 6: Log the interaction to Firestore
    convo_data = {
        "input": input_text,
        "output": output_text
    }
    firestore_client.collection("dumps").document(uid).set({
        "convo": firestore.ArrayUnion([convo_data])
    }, merge=True)

    # Step 7: Return the response
    return https_fn.Response(
        status=200,
        response=json.dumps({
            "uid": uid,
            "input": input_text,
            "output": output_text
        }),
        content_type="application/json"
    )


###################################
#   Question Generator Endpoint   #
###################################

### Question Generator Endpoint ###
@https_fn.on_request(region="asia-southeast1")
def qgenerator(req: https_fn.Request) -> https_fn.Response:

    firestore_client: firestore.Client = firestore.client()
    keys_data = firestore_client.collection("configs").document("v1").get().to_dict()
    openai_key = keys_data['qgen_key']
    openai_model = keys_data['qgen_model']

    # Step 1: Verify Firebase Token
    uid = verify_firebase_token(req)
    if not uid:
        return https_fn.Response(status=401, response="Unauthorized")

    try:
        # Step 3: Fetch user data
        user_ref = firestore_client.collection("users").document(uid)
        user_data = user_ref.get().to_dict()
        language = user_data['language_app']
        language = {"th": "Thai", "en": "English"}.get(language, language)

        # Step 4: Fetch latest job preference
        job_pref_ref = user_data["current_job_pref"]
        job_pref = job_pref_ref.get().to_dict()

        # Step 5: Fetch Resume in PDF
        resume_url = user_data["resume_url"]
        if not resume_url:
            hasResume = False
        else:
            hasResume = True
            response = requests.get(resume_url, stream=True, timeout=30)
            pdf_content_bytes = response.content
            base64_resume = base64.b64encode(pdf_content_bytes).decode('utf-8')

    except Exception as e:
        return https_fn.Response(
            status=500,
            response=json.dumps({"error": "Firestore retrieval error", "details": str(e)}),
            content_type="application/json"
        )
    
    # Step 6: Generate Interview Question via OpenAI
    try:
        openai_client = OpenAI(api_key=openai_key)

        parsed_job_pref = ', '.join(f"{k}: {v}" for k, v in job_pref.items())
        
        if hasResume:
            input_text = f"Based on my resume and the following job preference: {parsed_job_pref}, generate exactly 6 job interview questions in " + language + " language. Each question must include a 'question_title' and a 'question_type'. The 'question_type' must be one of the following: behavioral, cultural, technical, or motivational."
        else:
            input_text = f"Generate 6 job interview questions in " + language + " language based on the following job preference: {parsed_job_pref}. Each question must include a 'question_title' and a 'question_type'. The 'question_type' must be one of: behavioral, cultural, technical, or motivational."

        input_content = [
            {
                "type": "input_text",
                "text": input_text,
            }
        ]

        if hasResume:
            input_content.insert(0, {
                "type": "input_file",
                "filename": "resume.pdf",
                "file_data": f"data:application/pdf;base64,{base64_resume}",
            })

        # Define the shared JSON schema format
        response_format = {
            "format": {
                "type": "json_schema",
                "name": "job_interview_questions",
                "schema": {
                    "type": "object",
                    "properties": {
                        "questions": {
                            "type": "array",
                            "items": { 
                                "type": "object",
                                "properties": {
                                    "question_title": { "type": "string" },
                                    "question_type": { "type": "string" }
                                },
                                "required": ["question_title", "question_type"],
                                "additionalProperties": False
                            }
                        }
                    },
                    "required": ["questions"],
                    "additionalProperties": False
                },
                "strict": True
            }
        }

        # Call OpenAI client once with the prepared input
        ai_response = openai_client.responses.create(
            model=openai_model,
            input=[{
                "role": "user",
                "content": input_content
            }],
            text=response_format
        )

        output_text = ai_response.output_text

    except OpenAIError as e:
        return https_fn.Response(
            status=500,
            response=json.dumps({"error": "OpenAI API error", "details": str(e)}),
            content_type="application/json"
        )

    # Step 7: Save the generated output to the database
    questions = json.loads(output_text)['questions']

    # Create a Firestore Write Batch
    batch = firestore_client.batch()

    for index, question in enumerate(questions):
        question_ref = firestore_client.collection("questions").document()
        question_data = {
            "title": question["question_title"], 
            "type": question["question_type"],
            "uid": user_ref, 
            "job_preference": job_pref_ref,
            "is_favorite": False,
            "status": "unanswered",
            "filters": ["All", "Unanswered"]
            }
        batch.set(question_ref, question_data)

    try:
        batch.commit()
        print(f"Successfully bulk uploaded {len(questions)} questions.")
    except Exception as e:
        print(f"An error occurred during bulk upload: {e}")

    # Step 8: Return the response
    return https_fn.Response(
        status=200,
        response=json.dumps({
            "uid": uid,
            "useResume": hasResume,
            "input": input_text,
            "output": output_text
        }),
        content_type="application/json"
    )


###################################
#   Company Researcher Endpoint   #
###################################

### Company Researcher Endpoint ###
@https_fn.on_request(region="asia-southeast1")
def coresearch(req: https_fn.Request) -> https_fn.Response:

    firestore_client: firestore.Client = firestore.client()
    keys_data = firestore_client.collection("configs").document("v1").get().to_dict()
    openai_key = keys_data['coresearch_key']
    openai_model = keys_data['coresearch_model']

    # Step 1: Verify Firebase Token
    uid = verify_firebase_token(req)
    if not uid:
        return https_fn.Response(status=401, response="Unauthorized")

    try:
        # Step 3: Fetch user data
        user_ref = firestore_client.collection("users").document(uid)
        user_data = user_ref.get().to_dict()

        # Step 4: Fetch latest job preference
        job_pref_ref = user_data["current_job_pref"]
        job_pref = job_pref_ref.get().to_dict()
        job_company = job_pref['job_company']

    except Exception as e:
        return https_fn.Response(
            status=500,
            response=json.dumps({"error": "Firestore retrieval error", "details": str(e)}),
            content_type="application/json"
        )
    
    # Step 5: Generate Company Insights via OpenAI
    try:
        openai_client = OpenAI(api_key=openai_key)

        input_text = 'I am applying for a job at ' + job_company + ' and i need to do company research. Search 7 must known facts about ' + job_company  + ' from this or previous year. Make it a news headline style in both Thai and English language.'

        # Define the shared JSON schema format
        response_format = {
            "format": {
                "type": "json_schema",
                "name": "company_insight_extraction",
                "schema": {
                    "type": "object",
                    "properties": {
                        "headlines": {
                            "type": "array",
                            "items": {
                                "type": "object",
                                "properties": {
                                    "headline_en": { "type": "string" },
                                    "headline_th": { "type": "string" },
                                },
                                "required": ["headline_en", "headline_th"],
                                "additionalProperties": False
                            }
                        }
                    },
                    "required": ["headlines"],
                    "additionalProperties": False
                },
                "strict": True
            }
        }

        # Call OpenAI client once with the prepared input
        ai_response = openai_client.responses.create(
            model=openai_model,
            input=input_text,
            tools=[{
                "type": "web_search_preview",
                "search_context_size": "medium",
                "user_location":{
                    "type": "approximate"
                }
            }],
            tool_choice="required",
            text=response_format
        )

        output_text = ai_response.output_text

    except OpenAIError as e:
        return https_fn.Response(
            status=500,
            response=json.dumps({"error": "OpenAI API error", "details": str(e)}),
            content_type="application/json"
        )

    # Step 6: Log the interaction to Firestore
    insights = json.loads(output_text)['headlines']

    batch = firestore_client.batch()

    for index, insight_text in enumerate(insights):
        insight_ref = firestore_client.collection("companies").document()
        insight_data = {
            "title": insight_text['headline_en'],
            "title_th": insight_text['headline_th'],
            "uid": user_ref, 
            "index": index,
            "img_url": "",
            "company": job_company,
            }
        batch.set(insight_ref, insight_data)

    try:
        batch.commit()
        print(f"Successfully bulk uploaded {len(insights)} insights.")
    except Exception as e:
        print(f"An error occurred during bulk upload: {e}")

    # Step 7: Return the response
    return https_fn.Response(
        status=200,
        response=json.dumps({
            "uid": uid,
            "company": job_company,
            "input": input_text,
            "output": output_text
        }),
        content_type="application/json"
    )


###################################
#      Co Researcher Img Gen      #
###################################

@firestore_fn.on_document_created(region="asia-southeast1", document="companies/{insight_id}")
def coresearchImgGen(event: firestore_fn.Event[firestore_fn.DocumentSnapshot | None]) -> None:

    firestore_client: firestore.Client = firestore.client()
    keys_data = firestore_client.collection("configs").document("v1").get().to_dict()
    openai_key = keys_data['coresearch_imggen_key']
    openai_model = keys_data['coresearch_imggen_model']

    insight_id = event.params["insight_id"]

    headline = firestore_client.collection("companies").document(insight_id).get().to_dict()['title']
    prompt = "Create an image for the following news headline ("+ headline +")."

    # Gen image
    client = OpenAI(api_key=openai_key)
    response = client.images.generate(
        model=openai_model,
        prompt=prompt,
        response_format="url",
        size="1024x1024",
        quality="standard",
        n=1,
    )
    gen_img_url = response.data[0].url

    # Upload to Firebase Storage
    bucket_name = 'pay-e8c1e.firebasestorage.app'
    bucket = storage.bucket(bucket_name)
    file_name = f"co_research_images/{insight_id}.jpg"
    blob = bucket.blob(file_name)

    image_response = requests.get(gen_img_url, stream=True)
    blob.upload_from_file(image_response.raw, content_type=image_response.headers['Content-Type'])
    blob.make_public()

    # Write back to the database
    
    firestore_client.collection("companies").document(insight_id).update({
        "img_url": blob.public_url
    })


############################################
#  Question Interview Generator Endpoints  #
############################################

### Question Interview Generator API Endpoint ###
@https_fn.on_request(region="asia-southeast1")
def intvgenerator(req: https_fn.Request) -> https_fn.Response:

    # Step 1: Verify Firebase Token
    uid = verify_firebase_token(req)
    if not uid:
        return https_fn.Response(status=401, response="Unauthorized")

    try:
        # Step 2: Initialize Firestore client
        firestore_client: firestore.Client = firestore.client()

        # Step 3: Fetch questions data and include document ID
        user_ref = firestore_client.collection("users").document(uid)
        user_data = user_ref.get().to_dict()
        job_pref_ref = user_data['current_job_pref']
        job_pref = job_pref_ref.get().to_dict()
        questions_ref = firestore_client.collection("questions")
        query = questions_ref.where("uid", "==", user_ref).where("job_preference", "==", job_pref_ref).get()
        all_questions = [{"id": doc.id, **doc.to_dict()} for doc in query]
        qlimit = user_data['interview_q_count']

        if not query:
            return https_fn.Response(
                status=400,
                response=json.dumps({"error": "Error fetching questions"}),
                content_type="application/json"
            )

    except Exception as e:
        return https_fn.Response(
            status=500,
            response=json.dumps({"error": "Firestore retrieval error", "details": str(e)}),
            content_type="application/json"
        )
    
    try:
        # Step 4: Separate unanswered and answered questions
        unanswered_questions = [q for q in all_questions if q.get("status") == "unanswered"]
        answered_questions = [q for q in all_questions if q.get("status") == "answered"]

        # Step 5: Prioritize unanswered questions and pick randomly
        selected_questions = []
        num_unanswered = len(unanswered_questions)
        num_to_pick_from_unanswered = min(qlimit, num_unanswered)
        selected_questions.extend(random.sample(unanswered_questions, num_to_pick_from_unanswered))

        # If we haven't picked enough yet, pick from answered questions
        remaining_to_pick = qlimit - len(selected_questions)
        if remaining_to_pick > 0 and answered_questions:
            num_answered = len(answered_questions)
            num_to_pick_from_answered = min(remaining_to_pick, num_answered)
            selected_questions.extend(random.sample(answered_questions, num_to_pick_from_answered))
        
        response_data = [{
            "question_id": q["id"], 
            "title": q.get("title"),
            "type": q.get("type"),
            } for q in selected_questions]
    
    except Exception as e:
        return https_fn.Response(
            status=500,
            response=json.dumps({"error": "Randomize question error", "details": str(e)}),
            content_type="application/json"
        )
    
    # Step 6: Create answer documents for each question and collect references
    answer_refs = []

    for q in selected_questions:
        question_id = q["id"]
        question_title = q.get("title", "")
        question_type = q.get("type", "")

        answer_doc_ref = firestore_client.collection("questions") \
            .document(question_id) \
            .collection("answers") \
            .document()

        answer_data = {
            "question_title": question_title,
            "question_type": question_type,
            "status": "unanswered",
            "created_at": firestore.SERVER_TIMESTAMP,
            "answer_id": answer_doc_ref.id,
            "source": "interview",
            "author": "user",
        }

        answer_doc_ref.set(answer_data)

        # Collect reference to this answer document
        answer_refs.append(answer_doc_ref)


    # Step 7: Log the generated interview to Firestore
    interviews_ref = firestore_client.collection("interviews")
    new_interview_ref = interviews_ref.document()
    
    interview_data = {
        "uid": user_ref,
        "interview_id": new_interview_ref.id,
        "question_count": qlimit,
        # "questions": log_data,
        "answer_refs": answer_refs,  # List of DocumentReference objects
        "status": "created",
        "created_at": firestore.SERVER_TIMESTAMP,
        "finished_at": None,
        "job_title": job_pref['job_title'],
        "job_company": job_pref['job_company'],
        "type": "question"
    }

    new_interview_ref.set(interview_data)

    # Step 8: Return the response
    return https_fn.Response(
        status=200,
        response=json.dumps({
            "uid": uid,
            "questions": response_data,
            "question_count": qlimit,
            "interview_id": new_interview_ref.id
        }),
        content_type="application/json"
    )


###################################
#    Answer Analyst Endpoint      #
###################################

### Answer Analyst Endpoint ###
@https_fn.on_request(region="asia-southeast1")
def ansanalyst(req: https_fn.Request) -> https_fn.Response:

    firestore_client: firestore.Client = firestore.client()
    keys_data = firestore_client.collection("configs").document("v1").get().to_dict()
    openai_key = keys_data['ansanal_key']
    openai_model = keys_data['ansanal_model']

    # Step 1: Verify Firebase Token
    uid = verify_firebase_token(req)
    if not uid:
        return https_fn.Response(status=401, response="Unauthorized")
    
    # Step 2: Extract event body
    body_data = req.get_json(silent=True)
    if not body_data or 'question' not in body_data or 'answer' not in body_data or 'answer_id' not in body_data or 'question_id' not in body_data:
        return https_fn.Response(status=400, response="Invalid or missing body format.")
    question = body_data['question']
    answer = body_data['answer']
    question_id = body_data['question_id']
    answer_id = body_data['answer_id']
    
    # Step 5: Analyze answer via OpenAI
    instruction = "You are a job interview coach helping first-time job seekers succeed in job interviews."
    prompt = (
        "Evaluate the following job interview question and answer in the same language as provided.\n"
        "Give a score out of 5.\n"
        "Provide structured feedback with:\n"
        "- A concise headline (like a news headline)\n"
        "- A short analysis summary\n"
        "- Performance insights\n"
        "- Actionable tips for improvement\n"
        "If the answer is inappropriate or missing, give a score of 0.\n\n"
        f"Question: {question}\n"
        f"Answer: {answer}"
    )
    response_format = {
        "format": {
            "type": "json_schema",
            "name": "answer_insight_extraction",
            "schema": {
                "type": "object",
                "properties": {
                    "score": { "type": "integer" },
                    "analysis_summary": { "type": "string" },
                    "summary_headline": {"type": "string"},
                    "insights": { 
                        "type": "array",
                        "items": { "type": "string" }
                    },
                    "how_to_improve": {
                        "type": "array",
                        "items": { "type": "string" }
                    }
                },
                "required": ["score","analysis_summary","summary_headline","insights","how_to_improve"],
                "additionalProperties": False
            },
            "strict": True
        }
    }

    try:
        openai_client = OpenAI(api_key=openai_key)
        ai_response = openai_client.responses.create(
            model=openai_model,
            instructions=instruction,
            input=prompt,
            text=response_format
        )
        output_text = ai_response.output_text

    except OpenAIError as e:
        return https_fn.Response(
            status=500,
            response=json.dumps({"error": "OpenAI API error", "details": str(e)}),
            content_type="application/json"
        )

    # Step 6: Log the analysis to Firestore
    answer_ref = firestore_client.collection("questions").document(question_id).collection("answers").document(answer_id)
    analysis = json.loads(output_text)
    answer_data = {
        "score": analysis['score'],
        "summary": analysis['analysis_summary'],
        "insights": analysis['insights'],
        "improvements": analysis['how_to_improve'],
        "headline": analysis['summary_headline'],
        "status": "answered",
        "response": answer
    }
    answer_ref.set(answer_data, merge=True)

    question_ref = firestore_client.collection("questions").document(question_id)
    question_doc = question_ref.get()
    data = question_doc.to_dict()
    filters = data.get("filters", [])
    filters = [f for f in filters if f not in ["Unanswered"]]

    if "Answered" not in filters:
        filters.append("Answered")

    question_ref.set({"status": "answered", "filters": filters}, merge=True)

    # Step 7: Return the response
    return https_fn.Response(
        status=200,
        response=json.dumps({
            "uid": uid,
            "input": prompt,
            "output": output_text
        }),
        content_type="application/json"
    )


###################################
#   Interview Analyst Endpoint    #
###################################

### Interview Analyst Endpoint ###
@https_fn.on_request(region="asia-southeast1")
def intvanalyst(req: https_fn.Request) -> https_fn.Response:

    firestore_client: firestore.Client = firestore.client()
    keys_data = firestore_client.collection("configs").document("v1").get().to_dict()
    openai_key = keys_data['intvanal_key']
    openai_model = keys_data['intvanal_model']

    # Step 1: Verify Firebase Token
    uid = verify_firebase_token(req)
    if not uid:
        return https_fn.Response(status=401, response="Unauthorized")

    # Step 2: Extract event body
    body_data = req.get_json(silent=True)
    if not body_data or 'interview_id' not in body_data:
        return https_fn.Response(status=400, response="Invalid or missing body format.")
    interview_id = body_data['interview_id']

    try:
        # Step 4: Fetch answer data
        interview_ref = firestore_client.collection("interviews").document(interview_id)
        interview = interview_ref.get().to_dict()
        answer_refs = interview['answer_refs']

        answers = []
        scores = []


        fields_to_include = {"headline", "summary", "score", "improvements", "insights", "question_type"}
        for ans_ref in answer_refs:
            data = ans_ref.get().to_dict()
            filtered = {k: v for k, v in data.items() if k in fields_to_include}
            answers.append(filtered)

            sc = data.get("score", 0)
            scores.append(sc)

        ans_string = json.dumps(answers)


    except Exception as e:
        return https_fn.Response(
            status=500,
            response=json.dumps({"error": "Firestore retrieval error", "details": str(e)}),
            content_type="application/json"
        )
    
    # Step 5: Generate Interview Analysis via OpenAI
    try:
        client = OpenAI(api_key=openai_key)
        prompt = "Summarize my interview practice performance using the same language. Here are the performance analysis for each question." + ans_string
        response_format = {
            "format": {
                "type": "json_schema",
                "name": "interview_performance",
                "schema": {
                    "type": "object",
                    "properties": {
                        "score": { "type": "number" },
                        "analysis_summary": { "type": "string" },
                        "summary_headline": { "type": "string" },
                        "improvements": {
                            "type": "array",
                            "items": { "type": "string" }
                        },
                        "insights": {
                            "type": "array",
                            "items": { "type": "string" }
                        }
                    },
                    "required": ["score","analysis_summary","summary_headline","improvements","insights"],
                    "additionalProperties": False
                }
            }
        }

        response = client.responses.create(
            model=openai_model,
            input=prompt,
            text=response_format
        )

        output = json.loads(response.output_text)

    except OpenAIError as e:
        return https_fn.Response(
            status=500,
            response=json.dumps({"error": "OpenAI API error", "details": str(e)}),
            content_type="application/json"
        )
    
    # Step 5.5: Calculate the average score in 2 decimal place
    avg_score = round(sum(scores) / len(scores), 2) if scores else 0

    # Step 6: Log the interaction to Firestore
    interview_data = {
        "finished_at": firestore.SERVER_TIMESTAMP,
        "score": avg_score,
        "summary": output['analysis_summary'],
        "summary_title": output['summary_headline'],
        "improvements": output['improvements'],
        "insights": output['insights'],
        "status": "completed",
    }
    firestore_client.collection("interviews").document(interview_id).set(interview_data, merge=True)

    # Step 7: Return the response
    return https_fn.Response(
        status=200,
        response=json.dumps({
            "uid": uid,
            "input": interview_id,
        }),
        content_type="application/json"
    )


###################################
#     Convo Analyst Endpoints     #
###################################

### Convo Analyst Endpoint ###
@https_fn.on_request(region="asia-southeast1")
def convoanalyst(req: https_fn.Request) -> https_fn.Response:

    firestore_client: firestore.Client = firestore.client()
    keys_data = firestore_client.collection("configs").document("v1").get().to_dict()
    openai_key = keys_data['intvanal_key']
    openai_model = keys_data['intvanal_model']

    # Step 1: Verify Firebase Token
    uid = verify_firebase_token(req)
    if not uid:
        return https_fn.Response(status=401, response="Unauthorized")

    # Step 2: Extract event body
    body_data = req.get_json(silent=True)
    if not body_data or 'interview_id' not in body_data:
        return https_fn.Response(status=400, response="Invalid or missing body format.")
    interview_id = body_data['interview_id']
    raw_lang = body_data.get("intv_language", "en")
    language = {"th": "Thai", "en": "English"}.get(raw_lang, raw_lang)

    # Step 3: Fetch answer data
    try:
        interview_ref = firestore_client.collection("interviews").document(interview_id)
        interview = interview_ref.get().to_dict()
        convo = interview['convo']

    except Exception as e:
        return https_fn.Response(
            status=500,
            response=json.dumps({"error": "Firestore retrieval error", "details": str(e)}),
            content_type="application/json"
        )
    
    # Step 4: Transform the convo data
    try:
        transformed_convo = []
        for item in convo:
            role = item["role"]
            if role == "assistant":
                role = "Interviewer"
            transformed_convo.append(f"{role}: {item['content']}")

    except Exception as e:
        return https_fn.Response(
            status=500,
            response=json.dumps({"error": "Error transforming data", "details": str(e)}),
            content_type="application/json"
        )
    
    # Step 5: Generate Interview Analysis via OpenAI
    try:
        client = OpenAI(api_key=openai_key)
        prompt = f"Summarize my interview practice performance using {language} language. Give a score out of 5 with 2 decimal points. Provide performance insights and improvement opportunities. Here are the interview conversation: {transformed_convo}"
        response_format = {
            "format": {
                "type": "json_schema",
                "name": "interview_performance",
                "schema": {
                    "type": "object",
                    "properties": {
                        "score": { "type": "number" },
                        "analysis_summary": { "type": "string" },
                        "summary_headline": { "type": "string" },
                        "improvements": {
                            "type": "array",
                            "items": { "type": "string" }
                        },
                        "insights": {
                            "type": "array",
                            "items": { "type": "string" }
                        }
                    },
                    "required": ["score","analysis_summary","summary_headline","improvements","insights"],
                    "additionalProperties": False
                }
            }
        }

        response = client.responses.create(
            model=openai_model,
            input=prompt,
            text=response_format
        )

        output = json.loads(response.output_text)

    except OpenAIError as e:
        return https_fn.Response(
            status=500,
            response=json.dumps({"error": "OpenAI API error", "details": str(e)}),
            content_type="application/json"
        )

    # Step 6: Log the interaction to Firestore
    interview_data = {
        "finished_at": firestore.SERVER_TIMESTAMP,
        "score": output['score'],
        "summary": output['analysis_summary'],
        "summary_title": output['summary_headline'],
        "improvements": output['improvements'],
        "insights": output['insights'],
        "status": "completed",
    }
    firestore_client.collection("interviews").document(interview_id).set(interview_data, merge=True)

    # Step 7: Return the response
    return https_fn.Response(
        status=200,
        response=json.dumps({
            "uid": uid,
            "input": interview_id,
        }),
        content_type="application/json"
    )


###################################
#    Update Progress Endpoints    #
###################################

### update progress Endpoint ###
@https_fn.on_request(region="asia-southeast1")
def intvprogress(req: https_fn.Request) -> https_fn.Response:
    try:
        firestore_client: firestore.Client = firestore.client()
        keys_data = firestore_client.collection("configs").document("v1").get().to_dict()
        openai_key = keys_data['progress_key']
        openai_model = keys_data['progress_model']

        # Step 1: Verify Firebase Token
        uid = verify_firebase_token(req)
        if not uid:
            return https_fn.Response(status=401, response="Unauthorized")
        
        # Step 2: Parse Request Body
        body_data = req.get_json(silent=True)
        if not body_data or "interview_id" not in body_data:
            return https_fn.Response(status=400, response="Invalid or missing body format.")

        interview_id = body_data['interview_id']

        # Retrieve meta data
        interview_ref = firestore_client.collection("interviews").document(interview_id)
        interview_data = interview_ref.get().to_dict()

        user_ref = firestore_client.collection("users").document(uid)
        user_data = user_ref.get().to_dict()

        if 'current_progress' in user_data:
            progress_ref: firestore.DocumentReference = user_data.get('current_progress')
            progress_data = progress_ref.get().to_dict()
        else:
            progress_data = {
                "high_score": 0,
                "last_7_convo_score": [],
                "last_7_question_score": [],
                "last_14_score": [],
                "last_7_insights": [],
                "completed_intv_count": 0,
            }
            last_7_convo_score = []
            last_7_question_score = []

        interview_type = interview_data['type']
        raw_lang = user_data["language_app"]
        language = {"th": "Thai", "en": "English"}.get(raw_lang, raw_lang)

        # get queried data
        last_score = interview_data['score']
        last_session_date = interview_data['finished_at']

        # calculate output data
        high_score = max(interview_data['score'], progress_data['high_score'])

        if interview_type == "convo":
            last_7_convo_score = append_limit_item(
                progress_data['last_7_convo_score'], interview_data['score'], maxlen=7
            )
            last_7_question_score = progress_data['last_7_question_score']
        elif interview_type == "question":
            last_7_question_score = append_limit_item(
                progress_data['last_7_question_score'], interview_data['score'], maxlen=7
            )
            last_7_convo_score = progress_data['last_7_convo_score']

        last_14_score = append_limit_item(progress_data['last_14_score'], interview_data['score'], maxlen=14)

        insights_value = ", ".join(interview_data['insights'])
        last_7_insights = append_limit_item(progress_data['last_7_insights'], insights_value, maxlen=7)

        # averages with safe fallback
        last_3_avg = statistics.mean(last_14_score[-3:]) if last_14_score[-3:] else 0
        if last_14_score[-6:-3]:
            prev_3 = statistics.mean(last_14_score[-6:-3])
            last_3_change = last_3_avg / prev_3 - 1
        else:
            last_3_change = None

        last_7_avg = statistics.mean(last_14_score[-7:]) if last_14_score[-7:] else 0
        if last_14_score[-14:-7]:
            prev_7 = statistics.mean(last_14_score[-14:-7])
            last_7_change = last_7_avg / prev_7 - 1
        else:
            last_7_change = None

        completed_intv_count = progress_data['completed_intv_count'] + 1

        # generate output data
        client = OpenAI(api_key=openai_key)

        format = {
            "type": "json_schema",
            "name": "insights",
            "schema": {
                "type": "object",
                "properties": {
                    "summary_title": {"type": "string"},
                    "summary": {"type": "string"},
                    "auto_insights": {
                        "type": "array",
                        "items": {"type": "string"}
                    },
                    "improvements": {
                        "type": "array",
                        "items": {"type": "string"}
                    }
                },
                "required": ["summary_title", "summary", "auto_insights", "improvements"],
                "additionalProperties": False
            },
            "strict": True
        }

        instruction = (
            f"Summarize the interview practice progress using the latest summaries and scores. "
            f"Insights: {last_7_insights}. "
            f"Scores: {last_14_score[-7:]}"
        )
        prompt = f"Analyze in {language} language"

        response = client.responses.create(
            model=openai_model,
            input=[
                {"role": "system", "content": instruction},
                {"role": "user", "content": prompt}
            ],
            text={"format": format}
        )

        output = json.loads(response.output_text)

        summary_title = output['summary_title']
        summary = output['summary']
        auto_insights = output['auto_insights']
        improvements = output['improvements']

        # Write back to user collection
        progress_ref = user_ref.collection("progress").document()
        progress_data = {
            # generated
            "summary_title": summary_title,
            "summary": summary,
            "auto_insights": auto_insights,
            "improvements": improvements,

            # calculated
            "high_score": high_score,
            "last_7_convo_score": last_7_convo_score,
            "last_7_convo_score_pair": list(range(len(last_7_convo_score))),
            "last_7_question_score": last_7_question_score,
            "last_7_question_score_pair": list(range(len(last_7_question_score))),
            "last_3_avg": last_3_avg,
            "last_3_change": last_3_change,
            "last_7_avg": last_7_avg,
            "last_7_change": last_7_change,
            "completed_intv_count": completed_intv_count,
            "last_14_score": last_14_score,
            "last_7_insights": last_7_insights,

            # queried
            "last_score": last_score,
            "last_session_date": last_session_date,

            # meta data
            "created_at": datetime.now(timezone.utc),
        }
        progress_ref.set(progress_data)
        user_ref.set({"current_progress": progress_ref}, merge=True)

        return https_fn.Response(status=200, response="Progress updated successfully")

    except Exception as e:
        return https_fn.Response(status=400, response=f"Error: {str(e)}")


###################################
#     Upgrade User Endpoints      #
###################################

### Upgrade User Endpoint ###
@https_fn.on_request(
        region="asia-southeast1",
        cors=options.CorsOptions(cors_origins="*", cors_methods=["get"])
        )
def upgradeUser(req: https_fn.Request) -> https_fn.Response:

    # Only allow GET requests for the actual data
    if req.method != 'GET':
        return https_fn.Response(
            status=405,
            response=json.dumps({"error": "Method Not Allowed. Only GET requests are supported for this endpoint."}),
            headers={"Content-Type": "application/json"}
        )

    # Step 1: Get session ID from request parameters
    session_id = req.args.get("session_id")
    if not session_id:
        print("Error: Missing sessionId in request parameters")
        return https_fn.Response(
            status=400,
            response=json.dumps({"error": "Missing sessionId in request parameters"}),
            content_type="application/json"
        )

    try:
        # Step 2: Initialize Firestore client
        firestore_client: firestore.Client = firestore.client()

        keys_data = firestore_client.collection("configs").document("v1").get().to_dict()
        stripe_api_key = keys_data.get('stripe_secret_key')
        if not stripe_api_key:
            return https_fn.Response(
                status=500,
                response=json.dumps({"error": "Stripe API key not configured."}),
                content_type="application/json"
            )

        # Step 3: Make API call to Stripe
        stripe_session_url = f"https://api.stripe.com/v1/checkout/sessions/{session_id}"
        headers = {"Authorization": f"Bearer {stripe_api_key}"}
        stripe_response = requests.get(stripe_session_url, headers=headers)
        if not stripe_response.ok: # Check for 2xx status codes
            print(f"Stripe API error: {stripe_response.status_code} - {stripe_response.text}")
            return https_fn.Response(
                status=stripe_response.status_code,
                response=json.dumps({"error": "Stripe API call failed", "details": stripe_response.text}),
                content_type="application/json"
            )
        stripe_data = stripe_response.json()

        # Step 4: Validate Stripe response
        if not (stripe_data.get("status") == "complete" and
                stripe_data.get("payment_status") in ["paid", "no_payment_required"]):
            print(f"Stripe session validation failed: {stripe_data}")
            return https_fn.Response(
                status=400,
                response=json.dumps({"error": "Stripe session not complete or payment not successful"}),
                content_type="application/json"
            )
        
        amount_total = stripe_data.get("amount_total")
        metadata = stripe_data.get("metadata", {})
        user_id_from_stripe = metadata.get("user_id")
        purchase_plan = metadata.get("purchase_plan")
        expires_at_timestamp = stripe_data.get("expires_at")

        if not user_id_from_stripe or not purchase_plan:
            return https_fn.Response(
                status=400,
                response=json.dumps({"error": "Missing user_id or purchase_plan in Stripe metadata"}),
                content_type="application/json"
            )
        
        # Step 5: Calculate tier expiration date
        tier_expires_at_dt = datetime.fromtimestamp(expires_at_timestamp, tz=timezone.utc)

        if purchase_plan == "1mo":
            tier_expires_at = tier_expires_at_dt + timedelta(days=30)
        elif purchase_plan == "3mo":
            tier_expires_at = tier_expires_at_dt + timedelta(days=90)
        else:
            return https_fn.Response(
                status=400,
                response=json.dumps({"error": "Invalid purchased_plan specified in Stripe metadata"}),
                content_type="application/json"
            )
        
        # Step 6: Upgrade user tier in Firestore
        user_ref = firestore_client.collection("users").document(user_id_from_stripe)
        user_ref.set({
            "user_tier": "plus",
            "tierExpiresAt": tier_expires_at,
            "planId": purchase_plan,
            "tierUpgradedAt": firestore.SERVER_TIMESTAMP,
            "show_home_modal": True
        }, merge=True)

        # Step 7: Return the response
        return https_fn.Response(
            status=200,
            response=json.dumps({
                "uid": user_id_from_stripe,
                "message": "User tier upgraded successfully",
                "new_tier": "plus",
                "tier_expires_at": tier_expires_at.isoformat(),
                "purchase_plan": purchase_plan,
                "amount_total": amount_total,
            }),
            content_type="application/json"
        )

    except Exception as e:
        print(f"An unexpected error occurred: {e}")
        return https_fn.Response(
            status=500,
            response=json.dumps({"error": "Internal server error", "details": str(e)}),
            content_type="application/json"
        )


###################################
#     Downgrade Expired Tier      #
###################################

### Downgrade Expired Tier Cronjob Function ###
@scheduler_fn.on_schedule(schedule="every day 00:00", region="asia-southeast1")
def downgradeExpiredTier(event: scheduler_fn.ScheduledEvent) -> None:

    print("Starting daily tier downgrade check...")

    try:
        current_utc_time = datetime.now(timezone.utc)
        firestore_client: firestore.Client = firestore.client()
        expired_users_query = firestore_client.collection("users").where(
            "user_tier", "!=", "free"
        ).where(
            "tierExpiresAt", "<", current_utc_time
        ).stream()

        users_downgraded_count = 0

        for user_doc in expired_users_query:
            user_data = user_doc.to_dict()
            user_id = user_doc.id
            current_tier = user_data.get("user_tier")
            tier_expires_at = user_data.get("tierExpiresAt")
            print(f"User {user_id} (Current Tier: {current_tier}, Expires At: {tier_expires_at}) has an expired tier. Downgrading to 'free'...")

            # Update the user's tier to 'free'
            user_doc.reference.update({
                "user_tier": "free",
                "tierExpiresAt": firestore.DELETE_FIELD,
                "tierUpgradedAt": firestore.DELETE_FIELD,
                "interview_style": "friendly",
                "interview_focus": "standard",
                "show_home_modal": True
            })
            users_downgraded_count += 1

        print(f"Daily tier downgrade check completed. Total users downgraded: {users_downgraded_count}.")

    except Exception as e:
        print(f"An unexpected error occurred during tier downgrade: {e}", exc_info=True)
    print("Cron job finished.")


###################################
#         Interview Convo         #
###################################

### Interview Convo API Endpoint ###
@https_fn.on_request(region="asia-southeast1")
def interviewConvo(req: https_fn.Request) -> https_fn.Response:

    firestore_client: firestore.Client = firestore.client()
    keys_data = firestore_client.collection("configs").document("v1").get().to_dict()
    openai_key = keys_data['convo_key']
    openai_model = keys_data['convo_model']
    client = OpenAI(api_key=openai_key)

    is_continue = True

    # Step 1: Verify Firebase Token
    uid = verify_firebase_token(req)
    if not uid:
        return https_fn.Response(status=401, response="Unauthorized")

    # Step 2: Parse Request Body
    body_data = req.get_json(silent=True)
    if not body_data:
        return https_fn.Response(status=400, response="Invalid or missing body format.")

    interview_id = body_data.get('interview_id')
    if not interview_id:
        return https_fn.Response(status=400, response="Missing interview_id")
    
    create_intv = body_data.get('create_intv', False)
    intv_style = body_data.get('intv_style', "professional")
    timer = body_data.get('timer')
    convo_id = body_data.get('convo_id')
    user_msg = body_data.get('user_msg')
    raw_lang = body_data.get("intv_language", "en")
    intv_language = {"th": "Thai", "en": "English"}.get(raw_lang, raw_lang)
    resume_url = body_data.get("resume_url")
    user_name = body_data.get("user_name")
    job_position = body_data.get("job_position")
    job_company = body_data.get("job_company")
    
    # Step 3: create convo & seed first question
    if create_intv:
        try:
            # 1) create a durable conversation object
            conversation = client.conversations.create(metadata={"interview_id": interview_id, "style": intv_style})
            convo_id = conversation.id
            firestore_client.collection("interviews").document(interview_id).set({"convo_id": convo_id}, merge=True)

            # 2) seed instructions + get the first interviewer question
            base_instructions = (
                f"You are a job interviewer at {job_company}. Speak in a {intv_style} style. "
                f"You are interviewing {user_name} for the {job_position} at {job_company}"
                "Ask one concise question at a time. Avoid giving hints. "
                f"Use {intv_language} as the main language."
            )
            
            # 3) if resume_url is provided
            if resume_url:
                instructions = base_instructions + f" Optionally, you can refer to the candidate's resume provided when forming your questions."
                input_payload = [{
                    "role": "user",
                    "content": [
                        {"type": "input_file", "file_url": resume_url},
                        {"type": "input_text", "text": "Start the interview and ask the first question only."}
                    ]
                }]
            else:
                instructions = base_instructions
                input_payload = "Start the interview and ask the first question only."
            
            response = client.responses.create(
                model=openai_model,
                conversation=convo_id,
                store=True,
                instructions=instructions,
                input=input_payload
            )
            response_text = response.output_text
            print(convo_id)
            print(instructions)
            print(response_text)
            
        except Exception as e:
            return https_fn.Response(
                status=500,
                response=json.dumps({"error": "OpenAI create conversation", "details": str(e)}),
                content_type="application/json"
            )
    

    # Step 4: Timer Logic    
    else:
        # Handle timer (if provided)
        if timer is not None:
            try:
                timer = int(timer)
            except Exception:
                return https_fn.Response(status=400, response=json.dumps({"error": "Invalid timer value"}), content_type="application/json")
            
            if timer < 120:
                try:
                    response = client.responses.create(
                        model=openai_model,
                        conversation=convo_id,
                        store=True,
                        input=[
                            {
                                "role": "user",
                                "content": [{"type": "input_text", "text": user_msg}]
                            },
                            {
                                "role": "system",
                                "content": [{"type": "input_text", "text": "There are less than 3 minutes left in the interview. Politely inform the candidate and ask for any final questions. If user mentioned that there is no question to ask, politely end the interview and thank the candidate."}]
                            }
                        ],
                        text={
                            "format": {
                                "type": "json_schema",
                                "name": "ending_interview_convo",
                                "schema": {
                                    "type": "object",
                                    "properties": {
                                        "response_convo": {"type": "string"},
                                        "is_continue": {"type": "boolean"}
                                    },
                                    "required": ["response_convo", "is_continue"],
                                    "additionalProperties": False
                                },
                                "strict": True,
                            }
                        },
                        truncation="auto"
                    )
                    output = json.loads(response.output_text)
                    response_text = output['response_convo']
                    is_continue = output['is_continue']
                except Exception as e:
                    return https_fn.Response(
                        status=500,
                        response=json.dumps({"error": "OpenAI low time response", "details": str(e)}),
                        content_type="application/json"
                    )
                
            else:
                # Step 5: Normal chat continuation
                if not convo_id or not user_msg:
                    return https_fn.Response(status=400, response="Missing convo_id or user_msg for continuation")
                try:
                    response = client.responses.create(
                        model=openai_model,
                        conversation=convo_id,
                        store=True,
                        input=[{
                            "role": "user",
                            "content": [{"type": "input_text", "text": user_msg}]
                        }],
                        truncation="auto"
                    )
                    response_text = response.output_text
                except Exception as e:
                    return https_fn.Response(
                        status=500,
                        response=json.dumps({"error": "OpenAI continuation response error", "details": str(e)}),
                        content_type="application/json"
                    )


    # Step 6: Store assistant response
    try:
        convo_data = {
            'role': 'assistant',
            'content': response_text,
            'created_at': datetime.now(timezone.utc)
        }
        firestore_client.collection("interviews").document(interview_id).set({
            "convo": firestore.ArrayUnion([convo_data])
        }, merge=True)
    except Exception as e:
        return https_fn.Response(
            status=500,
            response=json.dumps({"error": "Error saving assistant message", "details": str(e)}),
            content_type="application/json"
        )
    
    # Step 7: Return result
    return https_fn.Response(
        status=200,
        response=json.dumps({
            "uid": uid,
            "interview_id": interview_id,
            "is_continue": is_continue,
            "response": response_text,
            "convo_id": convo_id
        }),
        content_type="application/json"
    )


###################################
#    Generate Resume Endpoints    #
###################################

### Generate Resume API Endpoint ###
@https_fn.on_request(region="asia-southeast1")
def genResume(req: https_fn.Request) -> https_fn.Response:

    firestore_client: firestore.Client = firestore.client()
    keys_data = firestore_client.collection("configs").document("v1").get().to_dict()
    openai_key = keys_data['genresume_key']
    openai_model = keys_data['genresume_model']

    # Step 1: Verify Firebase Token
    uid = verify_firebase_token(req)
    if not uid:
        return https_fn.Response(status=401, response="Unauthorized")
    
    # Step 2: Parse Request Body
    body_data = req.get_json(silent=True)
    required_fields = ['resume_type', 'language','resume_ref']
    if not body_data or not all(field in body_data for field in required_fields):
        return https_fn.Response(status=400, response="Invalid or missing body format.")
    if "job_pref_ref" in body_data:
        job_pref_ref = body_data['job_pref_ref']
    resume_type = body_data['resume_type']
    language = body_data['language']
    resume_ref = body_data['resume_ref']

    # Step 3: Fetch job preference data & Previous Resume Data
    job_info = None
    if resume_type == "job_specific":
        try:
            job_pref_doc = (
                firestore_client
                .collection("users")
                .document(uid)
                .collection("job_preferences")
                .document(job_pref_ref)
                .get()
            )
            job_info = job_pref_doc.to_dict()

            if not job_info:
                return https_fn.Response(
                    status=404,
                    response=json.dumps({"error": "Job preference not found"}),
                    content_type="application/json"
                )
        except Exception as e:
            return https_fn.Response(
                status=500,
                response=json.dumps({"error": "Error retrieving job preference", "details": str(e)}),
                content_type="application/json"
            )

    # Fetch user data for old resume
    user_ref = firestore_client.collection("users").document(uid)
    user_data = user_ref.get().to_dict()    
    resume_url = user_data["resume_url"]
    if not resume_url:
        return https_fn.Response(
            status=404,
            response=json.dumps({"error": "Resume URL not found"}),
            content_type="application/json"
        )
    
    # Query Old Resume
    try:
        resume_query = requests.get(resume_url, stream=True, timeout=30)
        resume_query.raise_for_status()
        pdf_content_bytes = resume_query.content
        base64_resume = base64.b64encode(pdf_content_bytes).decode('utf-8')
    except Exception as e:
        return https_fn.Response(
            status=500,
            response=json.dumps({"error": "Failed to fetch resume file", "details": str(e)}),
            content_type="application/json"
        )
    
    # Step 4: Compose prompt
    if resume_type == "job_specific":
        input_text = (
            f"Generate a professional, well-structured resume content in {language} language "
            f"tailored for the position of {job_info['job_title']} at {job_info['job_company']}. "
            f"Use the provided job description as a guide: {job_info['job_description']} "
            f"and highlight the most relevant skills, experiences, and achievements from the old resume. "
            f"Ensure the writing is concise, action-oriented, and aligned with common resume best practices "
            f"(quantify impact where possible, use strong action verbs, avoid repetition)."
        )
    else:
        input_text = (
            f"Generate a clean and professional resume in {language} language suitable for general job applications. "
            f"Focus on presenting transferable skills, education, and key achievements from the old resume in a clear and compelling way. "
            f"Ensure the resume is formatted with standard sections (Summary, Experience, Education, Skills) "
        )

    input_text += (
        "\n\nFollow this JSON schema carefully. Each field has specific expectations:\n"
        "- handle: A short name for this resume (e.g. 'Software Engineer Resume').\n"
        "- contact: Include phone, email, etc. If some info is not available, leave it blank.\n"
        "- skills: Extract skills from the old resume content, even if not explicitly listed.\n"
        "- proficiency in language should return either of 'Beginner', 'Limited', 'Professional', 'Native'.\n"
        "- education: Each entry should include degree, location, school, and period. 'other_details' is for small notes like 'Dean's List' or 'Full Scholarship'.\n"
        "- experience: Each entry should include company, location, role, period, experience_type, and 'details'.\n"
        "- details in experience: Return bullet points, separated by line breaks (\\n).\n"
        "- experience_type in experience: return the value either of 'Professional', 'Internship', 'Freelance / Contract', 'Personal Project', 'Volunteer', 'Academic / Research', 'Extracurricular / Club', 'Other'. \n"
        "- career_objective: A concise professional overview of the candidate.\n"
        "Ensure the JSON is valid, strictly follows this structure, and do not invent data."
    )

    input_content = [
        {
            "type": "input_file",
            "filename": "old_resume.pdf",
            "file_data": f"data:application/pdf;base64,{base64_resume}",
        },
        {
            "type": "input_text",
            "text": input_text,
        }
    ]

    response_format = {
        "format": {
            "type": "json_schema",
            "name": "resume_content",
            "strict": True,
            "schema": {
                "type": "object",
                "properties": {
                    "handle": { "type": "string" },
                    "career_objective": { "type": "string" },
                    "contact": {
                        "type": "object",
                        "properties": {
                            "fullname": { "type": "string" },
                            "email": { "type": "string" },
                            "phone": { "type": "string" },
                            "linkedin": { "type": "string" },
                            "line": { "type": "string" },
                            "website": { "type": "string" },
                            "portfolio": { "type": "string" },
                        },
                        "required": ["fullname", "email", "phone", "linkedin", "line", "website", "portfolio"],
                        "additionalProperties": False
                    },
                    "skills": {
                        "type": "object",
                        "properties": {
                            "hard": { 
                                "type": "array",
                                "items": { "type": "string" }
                            },
                            "soft": { 
                                "type": "array",
                                "items": { "type": "string" }
                            },
                            "tools": { 
                                "type": "array",
                                "items": { "type": "string" } 
                            },
                            "language": { 
                                "type": "array",
                                "items": { 
                                    "type": "object",
                                    "properties":{
                                        "language": { "type": "string" },
                                        "proficiency": { "type": "string" }
                                    },
                                    "required": ["language", "proficiency"],
                                    "additionalProperties": False
                                } 
                            }
                        },
                        "required": ["hard", "soft", "tools", "language"],
                        "additionalProperties": False
                    },
                    "education": {
                        "type": "array",
                        "items": { 
                            "type": "object",
                            "properties": {
                                "institute": { "type": "string" },
                                "degree": { "type": "string" },
                                "gpa": { "type": "string" },
                                "location": { "type": "string" },
                                "other_details": { "type": "string" },
                                "start_month": { "type": "string" },
                                "start_year": { "type": "string" },
                                "end_month": { "type": "string" },
                                "end_year": { "type": "string" },
                                "is_current": { "type": "boolean" }
                            },
                            "required": ["institute", "degree", "gpa", "location", "other_details", "start_month", "start_year", "end_month", "end_year", "is_current"],
                            "additionalProperties": False
                        }
                    },
                    "experience": {
                        "type": "array",
                        "items": { 
                            "type": "object",
                            "properties": {
                                "job_title": { "type": "string" },
                                "organization": { "type": "string" },
                                "experience_type": { "type": "string" },
                                "location": { "type": "string" },
                                "start_month": { "type": "string" },
                                "start_year": { "type": "string" },
                                "end_month": { "type": "string" },
                                "end_year": { "type": "string" },
                                "details": { "type": "string" },
                                "is_current": { "type": "boolean" },
                            },
                            "required": ["job_title", "organization", "experience_type", "location", "start_month", "start_year", "end_month", "end_year", "details", "is_current"],
                            "additionalProperties": False
                        }
                    },
                    "certificates": {
                        "type": "array",
                        "items": { 
                            "type": "object",
                            "properties": {
                                "title": { "type": "string" },
                                "issued_by": { "type": "string" },
                                "issued_month": { "type": "string" },
                                "issued_year": { "type": "string" },
                                "score": { "type": "string" }
                            },
                            "required": ["title", "issued_by", "issued_month", "issued_year", "score"],
                            "additionalProperties": False
                        }
                    }
                },
                "required": ["handle", "career_objective", "contact", "skills", "education", "experience", "certificates"],
                "additionalProperties": False
            }
        }
    }

    # Step 5: OpenAI integration
    try:
        openai_client = OpenAI(api_key=openai_key)
        ai_response = openai_client.responses.create(
            model=openai_model,
            input=[{
                "role": "user",
                "content": input_content
            }],
            text=response_format
        )
        output_text = json.loads(ai_response.output_text)

    except OpenAIError as e:
        return https_fn.Response(
            status=500,
            response=json.dumps({"error": "OpenAI API error", "details": str(e)}),
            content_type="application/json"
        )

    # Step 6: Save to Firestore
    try:
        output_text["resume_type"] = resume_type
        firestore_client.collection("resumes").document(resume_ref).set(output_text, merge=True)
    except Exception as e:
        return https_fn.Response(
            status=500,
            response=json.dumps({"error": "Failed to store resume", "details": str(e)}),
            content_type="application/json"
        )

    # Step 7: Return the response
    return https_fn.Response(
        status=200,
        response=json.dumps({
            "uid": uid,
            "output": resume_ref,
            "message": "Completed JSON resume generation",
            "type": resume_type
        }),
        content_type="application/json"
    )


###################################
#    Analyze Resume Endpoints     #
###################################

### Analyze Resume API Endpoint ###
@https_fn.on_request(region="asia-southeast1")
def analyzeResume(req: https_fn.Request) -> https_fn.Response:

    firestore_client: firestore.Client = firestore.client()
    keys_data = firestore_client.collection("configs").document("v1").get().to_dict()
    openai_key = keys_data['analresume_key']
    openai_model = keys_data['analresume_model']

    # Step 1: Verify Firebase Token
    uid = verify_firebase_token(req)
    if not uid:
        return https_fn.Response(status=401, response="Unauthorized")

    # Step 2: Parse and validate request body
    body_data = req.get_json(silent=True)
    if not body_data or "resume_ref" not in body_data:
        return https_fn.Response(
            status=400,
            response=json.dumps({"error": "Missing 'resume_ref' in request body"}),
            content_type="application/json"
        )
    resume_ref = body_data['resume_ref']

    # Step 3: Fetch resume data
    try:
        resume_doc = firestore_client.collection("resumes").document(resume_ref).get()
        resume_data = resume_doc.to_dict()
        if not resume_data or "resume_url" not in resume_data:
            return https_fn.Response(
                status=400,
                response=json.dumps({"error": "Resume not found or missing 'resume_url' field"}),
                content_type="application/json"
            )
        
        resume_url = resume_data['resume_url']

    except Exception as e:
        return https_fn.Response(
            status=500,
            response=json.dumps({"error": "Firestore retrieval error", "details": str(e)}),
            content_type="application/json"
        )
    
    # Step 4: Compose prompt for OpenAI
    input_text = (
        f"Please analyze the resume available at: {resume_url} "
        "and provide analysis according to the schema."
    )
    schema = {
                "type": "json_schema",
                "name": "resume_analysis",
                "schema": {
                    "type": "object",
                    "properties": {
                        "resume_status": {"type": "string"},
                        "resume_status_description": {"type": "string"},
                        "resume_summary": {"type": "string"},
                        "resume_improvements": {
                            "type": "array",
                            "items": {
                                "type": "object",
                                "properties": {
                                    "title": {"type": "string"},
                                    "why": {"type": "string"},
                                    "action": {"type": "string"}
                                },
                                "required": ["title", "why", "action"],
                                "additionalProperties": False
                                }}
                    },
                    "required": ["resume_status", "resume_status_description", "resume_summary", "resume_improvements"],
                    "additionalProperties": False
                }
            }
    
    # Step 5: Generate Interview Question via OpenAI
    try:
        client = OpenAI(api_key=openai_key)
        response = client.responses.create(
            model=openai_model,
            input=[
                {"role": "system", "content": input_text},
            ],
            text={"format": schema},
        )
        response_data = json.loads(response.output_text)

    except OpenAIError as e:
        return https_fn.Response(
            status=500,
            response=json.dumps({"error": "OpenAI API error", "details": str(e)}),
            content_type="application/json"
        )

    # Step 6: Log the data to Firestore
    try:
        firestore_client.collection("resumes").document(resume_ref).set(
            {"resume_anal": response_data}, 
            merge=True
        )
    except Exception as e:
        return https_fn.Response(
            status=500,
            response=json.dumps({"error": "Failed to write analysis to Firestore", "details": str(e)}),
            content_type="application/json"
        )

    # Step 7: Return the response
    return https_fn.Response(
        status=200,
        response=json.dumps({
            "status": "success",
            "resume_ref": resume_ref,
            "resume_status": response_data.get('resume_status'),
            "resume_status_description": response_data.get('resume_status_description'),
            "resume_summary": response_data.get('resume_summary'),
            "resume_anal_improvements": response_data.get('resume_improvements')
        }),
        content_type="application/json"
    )


###################################
#    Gen HTML Resume Endpoints    #
###################################

### Gen HTML Resume Endpoint ###
@https_fn.on_request(region="asia-southeast1")
def genResumeHTML(req: https_fn.Request) -> https_fn.Response:

    try:
        firestore_client: firestore.Client = firestore.client()
        keys_data = firestore_client.collection("configs").document("v1").get().to_dict()
        openai_key = keys_data['genresume_key']
        openai_model = keys_data['genresume_model']
        classic_template = keys_data.get("classic_template")
        modern_template = keys_data.get("modern_template")
    except Exception as e:
        return https_fn.Response(
            status=500,
            response=json.dumps({"error": "Config load error", "details": str(e)}),
            content_type="application/json"
        )

    # Step 1: Verify Firebase Token
    uid = verify_firebase_token(req)
    if not uid:
        return https_fn.Response(status=401, response="Unauthorized")
    
    # Step 2: Parse and validate request body
    body_data = req.get_json(silent=True)
    if not body_data or "resume_ref" not in body_data:
        return https_fn.Response(
            status=400,
            response=json.dumps({"error": "Missing 'resume_ref' in request body"}),
            content_type="application/json"
        )
    resume_ref = body_data['resume_ref']

    # Step 3: Fetch resume data
    try:
        resume_doc = firestore_client.collection("resumes").document(resume_ref).get()
        resume_data = resume_doc.to_dict()
        fields_to_keep = {"contact", "career_objective", "education", "experience", "certificates", "skills"}
        filtered_resume_data = {k: v for k, v in resume_data.items() if k in fields_to_keep}
        
        template = resume_data["template"]
        if template not in ("classic", "modern"):
            return https_fn.Response(
                status=400,
                response=json.dumps({"error": f"Unsupported template type: {template}"}),
                content_type="application/json"
            )

    except Exception as e:
        return https_fn.Response(
            status=500,
            response=json.dumps({"error": "Firestore retrieval error", "details": str(e)}),
            content_type="application/json"
        )
    
    # Step 5: Prepare the prompt
    system_prompt = (
        "You are an assistant that generates a professional resume in clean, valid HTML. "
        "You must output only one complete HTML document (<html>…</html>) that fits onto a single A4 page.\n\n"
        "Rules:\n"
        "- Always fit content within one A4 page. Adjust font size, margins, spacing, and section length automatically to achieve this.\n"
        "- You MAY rearrange sections (contact, skills, tools, experience, education, certificates, career objective) to best showcase the candidate’s strengths.\n"
        "- Decide intelligently which sections should come first or be emphasized, and which details may be hidden or minimized. "
        "For example: a strong education record can lead, but if weaker, push it later or omit details like GPA.\n"
        "- Apply the same reasoning for skills, tools, and experience (e.g., highlight standout sections, downplay weaker ones).\n"
        "- Rewrite, shorten, or expand text as needed so that the resume looks balanced and fits exactly one A4 page.\n"
        "- You may adjust font sizes and spacing, but keep readability high.\n"
        "- Each job-detail items in the HTML must start with a bullet point (•).\n"
        "- Always use the provided HTML template as the base.\n"
        "- Do not include commentary or explanations. Output HTML only.\n"
    )

    if template == "classic":
        html_template = classic_template
        user_content = {
            "html_template": html_template,
            "resume_data": filtered_resume_data
        }
    else:
        html_template = modern_template
        user_ref = firestore_client.collection("users").document(uid)
        user_data = user_ref.get().to_dict()    
        photo_url = user_data["photo_url"]
        user_content = {
            "html_template": html_template,
            "photo_url": photo_url,
            "resume_data": filtered_resume_data
        }

    # Step 6: Call OpenAI using Responses API or Chat Completion API
    try:
        openai_client = OpenAI(api_key=openai_key)
        ai_response = openai_client.responses.create(
            model=openai_model,
            instructions=system_prompt,
            input=json.dumps(user_content)
        )
        output_text = ai_response.output_text

        # Make sure HTML tags are included
        match = re.search(r"(?i)<html.*?</html>", output_text, re.DOTALL)
        html_output = match.group(0) if match else output_text

    except OpenAIError as e:
        return https_fn.Response(
            status=500,
            response=json.dumps({"error": "OpenAI API error", "details": str(e)}),
            content_type="application/json"
        )

    # Step 6: Log the data to Firestore
    try:
        firestore_client.collection("resumes").document(resume_ref).set(
            {"html_output": html_output}, merge=True
        )
    except Exception as e:
        return https_fn.Response(
            status=500,
            response=json.dumps({"error": "Failed to write html resume to Firestore", "details": str(e)}),
            content_type="application/json"
        )

    # Step 7: Return the response
    return https_fn.Response(
        status=200,
        response=json.dumps({
            "uid": uid,
            "resume_id": resume_ref,
            "html_written": True
        }),
        content_type="application/json"
    )


###################################
#   Question Analyst Endpoints    #
###################################

### Question Analysis Endpoint ###
@https_fn.on_request(region="asia-southeast1")
def questionAnalyst(req: https_fn.Request) -> https_fn.Response:
    firestore_client: firestore.Client = firestore.client()

    # Fetch OpenAI credentials from Firestore config
    config = firestore_client.collection("configs").document("v1").get().to_dict()
    openai_key = config['qanal_key']
    openai_model = config['qanal_model']
    client = OpenAI(api_key=openai_key)

    # Step 1: Verify Firebase Token
    uid = verify_firebase_token(req)
    if not uid:
        return https_fn.Response(status=401, response="Unauthorized")

    # Step 2: Parse and validate request body
    body = req.get_json(silent=True) or {}
    required_fields = ["task", "question", "question_ref"]
    missing_fields = [k for k in required_fields if k not in body]

    if missing_fields:
        return https_fn.Response(
            status=400,
            response=json.dumps({"error": "Missing required fields", "missing": missing_fields}),
            content_type="application/json",
        )

    # Extract request values
    task = body["task"]
    question = body["question"]
    question_ref = body["question_ref"]
    language = {"th": "Thai", "en": "English"}.get(body.get("language", "en"), "English")

    # Common system instruction for both tasks
    system_instruction = (
        "You are an expert interview coach for job-seekers. "
        "Be concise, practical, and actionable. Return only valid JSON matching the requested schema."
    )

    try:
        # Prepare task-specific settings
        if task == "reasoning":
            prompt = f"Explain why an interviewer asks this question and how to approach it in {language}.\nQuestion: {question}"
            schema = {
                "type": "json_schema",
                "name": "qanal_why_asked",
                "schema": {
                    "type": "object",
                    "properties": {
                        "explanation": {"type": "string"},
                        "how_to_approach": {"type": "string"}
                    },
                    "required": ["explanation", "how_to_approach"],
                    "additionalProperties": False
                }
            }

        elif task == "example":
            prompt = f"Provide an example answer for this interview question and a few short reasons why it works in {language}.\nQuestion: {question}"
            schema = {
                "type": "json_schema",
                "name": "qanal_example",
                "schema": {
                    "type": "object",
                    "properties": {
                        "example": {"type": "string"},
                        "why_it_works": {"type": "array", "items": {"type": "string"}}
                    },
                    "required": ["example", "why_it_works"],
                    "additionalProperties": False
                }
            }

        else:
            return https_fn.Response(
                status=400,
                response=json.dumps({"error": "Invalid task", "allowed": ["reasoning", "example"]}),
                content_type="application/json",
            )

        # Call OpenAI API
        response = client.responses.create(
            model=openai_model,
            input=[
                {"role": "system", "content": system_instruction},
                {"role": "user", "content": prompt}
            ],
            text={"format": schema},
        )
        response_data = json.loads(response.output_text)

        # Prepare Firestore update
        update_data = {}
        if task == "reasoning":
            update_data = {
                "why_asked": {
                    "explanation": response_data.get("explanation"),
                    "how_to_approach": response_data.get("how_to_approach"),
                }
            }
        elif task == "example":
            update_data = {
                "example": {
                    "example": response_data.get("example"),
                    "why_it_works": response_data.get("why_it_works"),
                }
            }

        # Update Firestore
        firestore_client.collection("questions").document(question_ref).set(update_data, merge=True)

        # Success response
        return https_fn.Response(
            status=200,
            response=json.dumps({"uid": uid, "task": task, **response_data}),
            content_type="application/json",
        )

    except Exception as e:
        return https_fn.Response(
            status=500,
            response=json.dumps({"error": "Server error", "details": str(e)}),
            content_type="application/json"
        )


# ###################################
# #      Enrich tips Endpoints      #
# ###################################

# ### Generate tips Endpoint ###
# @https_fn.on_request(region="asia-southeast1")
# def enrichTips(req: https_fn.Request) -> https_fn.Response:

#     openai_key = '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'
#     openai_model = 'gpt-4o'
#     client = OpenAI(api_key=openai_key)
    
#     firestore_client: google.cloud.firestore.Client = firestore.client()
#     col_tips_ref = firestore_client.collection("tips")
#     query = col_tips_ref.get()
#     tip_refs = [doc.reference for doc in query]

#     for tip_ref in tip_refs[18:]:
#         try:
#             tip_data = tip_ref.get().to_dict()
#             tip_data_str = json.dumps(tip_data, ensure_ascii=False)
        
#         except OpenAIError as e:
#             return https_fn.Response(
#                 status=500,
#                 response=json.dumps({"error": "Headline & category fetching error", "details": str(e)}),
#                 content_type="application/json"
#             )
        
#         prompt = "Translate the provided article data into Thai: " + tip_data_str

#         # Step 5: Generate Interview Question via OpenAI
#         try:
#             response = client.responses.create(
#                 model=openai_model,
#                 input=prompt,
#                 text={
#                     "format": {
#                         "type": "json_schema",
#                         "name": "translation",
#                         "schema": {
#                             "type": "object",
#                             "properties": {
#                                 "headline": { "type": "string" },
#                                 "summary": { "type": "string" },
#                                 "tip1_title": { "type": "string" },
#                                 "tip1_body": { "type": "string" },
#                                 "tip2_title": { "type": "string" },
#                                 "tip2_body": { "type": "string" },
#                                 "tip3_title": { "type": "string" },
#                                 "tip3_body": { "type": "string" },
#                                 "recap": { "type": "string" },
#                                 "who_it_for": {
#                                     "type": "array",
#                                     "items": { "type": "string" },
#                                 },
#                             },
#                             "required": ["headline", "summary", "tip1_title", "tip1_body", "tip2_title", "tip2_body", "tip3_title", "tip3_body", "recap", "who_it_for"],
#                             "additionalProperties": False
#                         },
#                         "strict": True
#                     }
#                 }
#             )
#             tips = json.loads(response.output_text)

#         except OpenAIError as e:
#             return https_fn.Response(
#                 status=500,
#                 response=json.dumps({"error": "OpenAI API error", "details": str(e)}),
#                 content_type="application/json"
#             )
        

#         try:
#             tip_data = {
#                 "headline_th": tips['headline'],
#                 "summary_th": tips['summary'],
#                 "tip1_title_th": tips['tip1_title'],
#                 "tip1_body_th": tips['tip1_body'],
#                 "tip2_title_th": tips['tip2_title'],
#                 "tip2_body_th": tips['tip2_body'],
#                 "tip3_title_th": tips['tip3_title'],
#                 "tip3_body_th": tips['tip3_body'],
#                 "who_it_for_th": tips['who_it_for'],
#                 "recap_th": tips['recap'],
#             }

#             tip_ref.set(tip_data, merge=True)

#         except OpenAIError as e:
#             return https_fn.Response(
#                 status=500,
#                 response=json.dumps({"error": "Writing error", "details": str(e)}),
#                 content_type="application/json"
#             )

#     # Step 7: Return the response
#     return https_fn.Response(
#         status=200,
#         response=json.dumps({
#             "count": "OK",
#         }),
#         content_type="application/json"
#     )


# ###################################
# #     Create tip img Endpoints    #
# ###################################

# ### Create tip img Endpoint ###
# @https_fn.on_request(region="asia-southeast1")
# def gentipimg(req: https_fn.Request) -> https_fn.Response:

#     openai_key = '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'
#     openai_model = 'gpt-4o'
#     client = OpenAI(api_key=openai_key)
    
#     firestore_client: google.cloud.firestore.Client = firestore.client()
#     col_tips_ref = firestore_client.collection("tips")
#     all_docs = col_tips_ref.get()
#     tip_refs = [
#         doc.reference for doc in all_docs if 'img_url' not in doc.to_dict()
#     ]

#     print(tip_refs)

#     artstyle = "A 3D digital illustration in a clean, cartoon style with thick black outlines, rounded expressive characters, and a warm, pastel green color palette. The characters are diverse and stylized with exaggerated, casual poses and friendly facial expressions. The composition is simple and playful, often including small props like dogs, clipboards, laptops, or clocks. The visual tone is approachable, dynamic, and modern, resembling editorial illustrations or tech explainer art."

#     for tip_ref in tip_refs:
#         try:
#             tip_data = tip_ref.get().to_dict()
#             headline = tip_data['headline']
        
#         except OpenAIError as e:
#             return https_fn.Response(
#                 status=500,
#                 response=json.dumps({"error": "Headline & category fetching error", "details": str(e)}),
#                 content_type="application/json"
#             )
        
#         prompt="Create a friendly image to be used as a blog thumbnail based on this headline: " + headline + ". art style: "+ artstyle

#         # Step 5: Generate Interview Question via OpenAI
#         try:
#             # Gen image
#             response = client.images.generate(
#                 model='dall-e-3',
#                 prompt= prompt,
#                 response_format="url",
#                 size="1024x1024",
#                 quality="standard",
#                 n=1,
#             )
#             gen_img_url = response.data[0].url

#             # Upload to Firebase Storage
#             bucket_name = 'pay-e8c1e.firebasestorage.app'
#             bucket = storage.bucket(bucket_name)
#             file_name = f"tips_images/{tip_ref}.jpg"
#             blob = bucket.blob(file_name)

#             image_response = requests.get(gen_img_url, stream=True)
#             blob.upload_from_file(image_response.raw, content_type=image_response.headers['Content-Type'])
#             blob.make_public()

#             # Write back to the database
#             tip_ref.update({"img_url": blob.public_url})

#         except OpenAIError as e:
#             return https_fn.Response(
#                 status=500,
#                 response=json.dumps({"error": "OpenAI API error", "details": str(e)}),
#                 content_type="application/json"
#             )

#     # Step 7: Return the response
#     return https_fn.Response(
#         status=200,
#         response=json.dumps({
#             "count": "OK",
#         }),
#         content_type="application/json"
#     )


# ###################################
# #    Update progress Endpoints    #
# ###################################

# @firestore_fn.on_document_updated(region="asia-southeast1", document="interviews/{interview_id}")
# def intvprogress(event: firestore_fn.Event[firestore_fn.DocumentSnapshot | None]) -> None:

#     firestore_client: firestore.Client = firestore.client()
#     keys_data = firestore_client.collection("configs").document("v1").get().to_dict()
#     openai_key = keys_data['progress_key']
#     openai_model = keys_data['progress_model']

#     interview_id = event.params["interview_id"]

#     # Step 1: Retrieve meta data
#     interview_ref = firestore_client.collection("interviews").document(interview_id)
#     interview_data = interview_ref.get().to_dict()
#     user_ref = interview_data['uid']
#     user_data = user_ref.get().to_dict()
#     language = user_data['language_app']

#     # Step 2: Retrieve all completed interviews
#     completed_intv_query = firestore_client.collection("interviews") \
#         .where("uid", "==", user_ref) \
#         .where("status", "==", "completed") \
#         .order_by("finished_at", direction=firestore.Query.DESCENDING)
    
#     completed_count_result = completed_intv_query.count().get()
#     completed_count = completed_count_result[0][0].value if completed_count_result else 0
#     completed_docs = list(completed_intv_query.limit(7).stream())
#     completed_list = [doc.to_dict() or {} for doc in completed_docs]
#     stitched_summary = "\n\n".join([d.get("summary", "") for d in completed_list if d.get("summary")])

#     # Extract latest interview category scores
#     new_data = interview_ref.get().to_dict() or {}
#     arr_behavioral = new_data.get('score_behavioral', []) or []
#     arr_motivational = new_data.get('score_motivational', []) or []
#     arr_technical = new_data.get('score_technical', []) or []
#     arr_cultural = new_data.get('score_cultural', []) or []

#     # Step 2.5: Get last progress
#     last_progress_q = user_ref.collection("progress") \
#         .order_by("created_at", direction=firestore.Query.DESCENDING) \
#         .limit(1).stream()
#     last_doc = next(last_progress_q, None)
#     last_data = last_doc.to_dict() if last_doc else {}

#     # Previous averages and counts (default to 0)
#     last_counts = {
#         'behavioral': last_data.get('count_behavioral_score', 0),
#         'motivational': last_data.get('count_motivational_score', 0),
#         'technical': last_data.get('count_technical_score', 0),
#         'cultural': last_data.get('count_cultural_score', 0),
#     }
#     last_avgs = {
#         'behavioral': last_data.get('avg_behavioral_score', 0.0),
#         'motivational': last_data.get('avg_motivational_score', 0.0),
#         'technical': last_data.get('avg_technical_score', 0.0),
#         'cultural': last_data.get('avg_cultural_score', 0.0),
#     } 

#     # Step 3: Calculate new overall stats
#     new_score = float(new_data.get('score', 0))
#     prev_overall_avg = last_data.get('avg_score', 0)
#     if completed_count > 1:
#         new_avg = round((new_score + (prev_overall_avg * (completed_count - 1))) / completed_count, 2)
#     else:
#         new_avg = new_score
#     new_high = max(last_data.get('high_score', 0), new_score)

#     # Step 4: Calculate new category averages & counts using arrays
#     avg_behavioral, count_behavioral = calc_avg_count_from_array('behavioral', arr_behavioral, last_counts, last_avgs)
#     avg_motivational, count_motivational = calc_avg_count_from_array('motivational', arr_motivational, last_counts, last_avgs)
#     avg_technical, count_technical = calc_avg_count_from_array('technical', arr_technical, last_counts, last_avgs)
#     avg_cultural, count_cultural = calc_avg_count_from_array('cultural', arr_cultural, last_counts, last_avgs)

#     # Step 4: Generate insights using OpenAI
#     client = OpenAI(api_key=openai_key)

#     format = {
#         "type": "json_schema",
#         "name": "insights",
#         "schema": {
#             "type": "object",
#             "properties": {
#                 "summary": {"type": "string"},
#                 "summary_headline": {"type": "string"},
#                 "improvements": {
#                     "type": "array",
#                     "items": {"type": "string"},
#                 },
#                 "strengths": {
#                     "type": "array",
#                     "items": {"type": "string"},
#                 },
#                 "weaknesses": {
#                     "type": "array",
#                     "items": {"type": "string"},
#                 },
#             },
#             "required": ["summary", "summary_headline", "improvements", "strengths", "weaknesses"],
#             "additionalProperties": False
#         },
#         "strict": True
#     }

#     prompt = "You are an interview coach. You are provided with summaries of my recent interview performance summary. Identify improvement trends and provide analysis using the " + language + " language. Include one news headline alike title for high engagement. Be encouraging." + stitched_summary

#     response = client.responses.create(
#         model=openai_model,
#         input=prompt,
#         text={"format": format}
#     )

#     # Access the output text from the response
#     response_data = json.loads(response.output_text)

#     # Extract specific fields from the response
#     summary = response_data.get("summary", "")
#     summary_title = response_data.get("summary_headline", "")
#     improvements = response_data.get("improvements", [])
#     strengths = response_data.get("strengths", [])
#     weaknesses = response_data.get("weaknesses", [])

#     # Step 5: Write back to user collection
#     progress_ref = user_ref.collection("progress").document()
#     progress_data = {
#         "summary": summary,
#         "summary_title": summary_title,
#         "completed_intv_count": completed_count,
#         "high_score": new_high,
#         "avg_score": new_avg,
#         "last_score": new_score,
#         "last_7_score": list(reversed([d.get('score') for d in completed_list if d.get('score') is not None])),
#         "improvements": improvements,
#         "strengths": strengths,
#         "weaknesses": weaknesses,
#         "created_at": firestore.SERVER_TIMESTAMP,
#         "avg_behavioral_score": avg_behavioral,
#         "avg_motivational_score": avg_motivational,
#         "avg_technical_score": avg_technical,
#         "avg_cultural_score": avg_cultural,
#         "count_behavioral_score": count_behavioral,
#         "count_motivational_score": count_motivational,
#         "count_technical_score": count_technical,
#         "count_cultural_score": count_cultural,
#     }
#     progress_ref.set(progress_data)

#     user_ref.set({"current_progress": progress_ref}, merge=True)


# ###################################
# #     Generate tips Endpoints     #
# ###################################

# ### Generate tips Endpoint ###
# @https_fn.on_request(region="asia-southeast1")
# def gentips(req: https_fn.Request) -> https_fn.Response:

#     openai_key = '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'
#     openai_model = 'gpt-4o'
    
#     # Step 5: Generate Interview Question via OpenAI
#     try:
#         client = OpenAI(api_key=openai_key)
#         prompt = "You are an job interview coach expert and about to create a website to coach people online. Generate 40 articles title that will result in high engagement rate. Limited the articles categories to Interview Fundamentals, Preparation Strategies, Question and Answer Guides, Soft Skills and Mindset, Post-Interview Success, Special Situations, Tools and Resources"
#         response = client.responses.create(
#             model=openai_model,
#             input=prompt,
#             text={
#                 "format": {
#                     "type": "json_schema",
#                     "name": "article_list",
#                     "schema": {
#                         "type": "object",
#                         "properties": {
#                             "articles": {
#                                 "type": "array",
#                                 "items": { 
#                                     "type": "object" ,
#                                     "properties": {
#                                         "headline": { "type": "string" },
#                                         "category": { "type": "string" },
#                                     },
#                                     "required": ["headline", "category"],
#                                     "additionalProperties": False
#                                 },
#                             },
#                         },
#                         "required": ["articles"],
#                         "additionalProperties": False
#                     },
#                     "strict": True
#                 }
#             }
#         )
#         myList = json.loads(response.output_text)['articles']

#     except OpenAIError as e:
#         return https_fn.Response(
#             status=500,
#             response=json.dumps({"error": "OpenAI API error", "details": str(e)}),
#             content_type="application/json"
#         )

#     firestore_client: firestore.Client = firestore.client()
#     batch = firestore_client.batch()

#     for n in myList:
#         tip_ref = firestore_client.collection("tips").document()

#         tip_data = {
#                 "headline": n['headline'],
#                 "category": n['category'],
#                 "summary": "",
#                 "tip1_title": "",
#                 "tip1_body": "",
#                 "tip2_title": "",
#                 "tip2_body": "",
#                 "tip3_title": "",
#                 "tip3_body": "",
#                 "who_it_for": "",
#                 "recap": "",
#                 "img_url": "",
#             }
#         batch.set(tip_ref, tip_data)

#     try:
#         batch.commit()
#         print(f"Successfully bulk uploaded {len(myList)} insights.")
#     except Exception as e:
#         print(f"An error occurred during bulk upload: {e}")

#     # Step 7: Return the response
#     return https_fn.Response(
#         status=200,
#         response=json.dumps({
#             "count": len(myList),
#         }),
#         content_type="application/json"
#     )


# ###################################
# #        On User Creation         #
# ###################################

# @firestore_fn.on_document_created(region="asia-southeast1", document="users/{uid}")
# def userCreation(event: firestore_fn.Event[firestore_fn.DocumentSnapshot | None]) -> None:

#     uid = event.params["uid"]

#     # Create suggested tips
#     firestore_client: firestore.Client = firestore.client()
#     suggested_tips = [
#         firestore_client.collection("tips").document("02iQpHtO3EbFtP8lEzWc"),
#         firestore_client.collection("tips").document("0VWDWkicghtfZU3hQDSR"),
#         firestore_client.collection("tips").document("88v57eTsmTqkeTabq3Gw")
#     ]

#     # Write back to the database
#     firestore_client.collection("users").document(uid).update({
#         "suggested_tips": suggested_tips
#     })


# ###################################
# #    Gen Downloadable Resume      #
# ###################################

# ### Gen Downloadable Resume API Endpoint ###
# @https_fn.on_request(region="asia-southeast1")
# def genResumePDF(req: https_fn.Request) -> https_fn.Response:

#     firestore_client: firestore.Client = firestore.client()

#     # Step 1: Verify Firebase Token
#     uid = verify_firebase_token(req)
#     if not uid:
#         return https_fn.Response(status=401, response="Unauthorized")
    
#     # Step 2: Parse and validate request body
#     body_data = req.get_json(silent=True)
#     if not body_data or "resume_ref" not in body_data:
#         return https_fn.Response(
#             status=400,
#             response=json.dumps({"error": "Missing 'resume_ref' in request body"}),
#             content_type="application/json"
#         )
#     resume_ref = body_data['resume_ref']

#     try:
#         # Step 3: Fetch resume data
#         resume_doc = firestore_client.collection("resumes").document(resume_ref).get()
#         resume_data = resume_doc.to_dict()
#         html_output = resume_data['html_output']

#     except Exception as e:
#         return https_fn.Response(
#             status=500,
#             response=json.dumps({"error": "Firestore retrieval error", "details": str(e)}),
#             content_type="application/json"
#         )
    
#     # Step 4: Generate PDF
#     try:
#         print("placeholder")

#     except Exception as e:
#         return https_fn.Response(
#             status=500,
#             response=json.dumps({"error": "Generate PDF error", "details": str(e)}),
#             content_type="application/json"
#         )

#     # Step 5: Store in Firebase Storage
#     try:
#         downloard_url = "https://firebasestorage.googleapis.com/v0/b/pay-e8c1e.firebasestorage.app/o/users%2F8qGO2p9bUnPzkaDDzJ3Zt8g85Fg1%2Fresumes%2FEmployee%20Certificate_%20Sean%20Theerakorn%20(1).pdf?alt=media&token=ab78a87c-2d74-4ca7-a65e-ec909994418c"
#         firestore_client.collection("resumes").document(resume_ref).set({
#             "resume_url": downloard_url
#         }, merge=True)

#     except Exception as e:
#         return https_fn.Response(
#             status=500,
#             response=json.dumps({"error": "Storage upload error", "details": str(e)}),
#             content_type="application/json"
#         )

#     # Step 6: Return the response
#     return https_fn.Response(
#         status=200,
#         response=json.dumps({
#             "uid": uid,
#             "downloard_url": downloard_url
#         }),
#         content_type="application/json"
#     )