from .roles import is_agent, is_manager


def roles(request):
    user = request.user
    return {"is_agent": is_agent(user), "is_manager": is_manager(user)}
