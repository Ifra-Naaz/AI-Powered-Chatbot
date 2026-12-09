import json
import os
import requests

from django.conf import settings
from django.http import JsonResponse, StreamingHttpResponse
from django.shortcuts import render, get_object_or_404
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.decorators.http import require_POST

from .models import Conversation, Message

from django.db import connection
try:
    with connection.schema_editor() as schema_editor:
        for model in [Conversation, Message]:
            if model._meta.db_table not in connection.introspection.table_names():
                schema_editor.create_model(model)
except Exception:
    pass
def get_session_key(request):
    if not request.session.session_key:
        request.session.create()
    return request.session.session_key


@ensure_csrf_cookie
def home(request):
    if request.method == "GET":
        get_session_key(request)
        return render(request, "chat/index.html")

    if request.method == "POST":
        session_key = get_session_key(request)
        user_message = request.POST.get("message", "").strip()
        conversation_id = request.POST.get("conversation_id")

        if not user_message:
            return JsonResponse(
                {"error": "Please enter a message."},
                status=400,
            )

        if conversation_id:
            conversation = get_object_or_404(
                Conversation,
                id=conversation_id,
                session_key=session_key,
            )
        else:
            conversation = Conversation.objects.create(
                session_key=session_key,
                title=user_message[:50],
            )

        previous_messages = list(
            Message.objects.filter(
                conversation=conversation
            ).order_by("-created_at")[:10]
        )
        previous_messages.reverse()

        Message.objects.create(
            conversation=conversation,
            role="user",
            content=user_message,
        )

        groq_api_key = getattr(settings, "GROQ_API_KEY", None) or os.getenv("GROQ_API_KEY")
        groq_model = getattr(settings, "GROQ_MODEL", "openai/gpt-oss-20b")

        def generate_response():
            full_reply = ""

            try:
                if groq_api_key:
                    messages_payload = [
                        {
                            "role": "system",
                            "content": "You are a helpful AI study assistant. Answer clearly and simply.",
                        }
                    ]
                    for msg in previous_messages:
                        messages_payload.append({"role": msg.role, "content": msg.content})
                    messages_payload.append({"role": "user", "content": user_message})

                    response = requests.post(
                        "https://api.groq.com/openai/v1/chat/completions",
                        headers={
                            "Authorization": f"Bearer {groq_api_key}",
                            "Content-Type": "application/json",
                        },
                        json={
                            "model": groq_model,
                            "messages": messages_payload,
                            "stream": True,
                        },
                        stream=True,
                        timeout=(10, 180),
                    )
                    response.raise_for_status()

                    for line in response.iter_lines():
                        if line:
                            decoded = line.decode("utf-8")
                            if decoded.startswith("data: "):
                                data_str = decoded[6:]
                                if data_str.strip() == "[DONE]":
                                    break
                                data = json.loads(data_str)
                                chunk = data["choices"][0]["delta"].get("content", "")
                                if chunk:
                                    full_reply += chunk
                                    yield chunk
                else:
                    prompt = (
                        "You are a helpful AI study assistant. "
                        "Answer clearly and simply.\n\n"
                    )
                    for msg in previous_messages:
                        if msg.role == "user":
                            prompt += f"User: {msg.content}\n"
                        else:
                            prompt += f"Assistant: {msg.content}\n"
                    prompt += f"User: {user_message}\nAssistant:"

                    response = requests.post(
                        "http://localhost:11434/api/generate",
                        json={
                            "model": "llama3.2:1b",
                            "prompt": prompt,
                            "stream": True,
                        },
                        stream=True,
                        timeout=(10, 180),
                    )
                    response.raise_for_status()

                    for line in response.iter_lines():
                        if line:
                            data = json.loads(line)
                            chunk = data.get("response", "")
                            if chunk:
                                full_reply += chunk
                                yield chunk
                            if data.get("done"):
                                break

                if full_reply.strip():
                    Message.objects.create(
                        conversation=conversation,
                        role="assistant",
                        content=full_reply,
                    )

            except requests.exceptions.RequestException as e:
                print("AI API error:", repr(e))
                yield "\n[Error: Could not connect to AI service.]"

            except Exception as e:
                print("Chatbot error:", repr(e))
                yield "\n[Error: Something went wrong.]"

        streaming_response = StreamingHttpResponse(
            generate_response(),
            content_type="text/plain; charset=utf-8",
        )
        streaming_response["X-Conversation-ID"] = str(conversation.id)
        return streaming_response

    return JsonResponse(
        {"error": "Method not allowed."},
        status=405,
    )


def conversation_list(request):
    session_key = get_session_key(request)
    conversations = Conversation.objects.filter(
        session_key=session_key
    ).order_by("-updated_at")

    data = [
        {
            "id": conversation.id,
            "title": conversation.title,
        }
        for conversation in conversations
    ]

    return JsonResponse(data, safe=False)


def conversation_detail(request, conversation_id):
    session_key = get_session_key(request)
    conversation = get_object_or_404(
        Conversation,
        id=conversation_id,
        session_key=session_key,
    )

    messages = conversation.messages.order_by("created_at")

    data = [
        {
            "role": message.role,
            "content": message.content,
        }
        for message in messages
    ]

    return JsonResponse(data, safe=False)


@require_POST
def delete_conversation(request, conversation_id):
    session_key = get_session_key(request)
    conversation = get_object_or_404(
        Conversation,
        id=conversation_id,
        session_key=session_key,
    )

    conversation.delete()

    return JsonResponse({
        "success": True,
        "message": "Conversation deleted successfully."
    })