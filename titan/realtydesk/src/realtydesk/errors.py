"""Typed errors for RealtyDesk."""
class RealtyDeskError(Exception): pass
class ValidationError(RealtyDeskError): pass
class NotFoundError(RealtyDeskError): pass
class ConflictError(RealtyDeskError): pass
class AuthError(RealtyDeskError): pass
class StateError(RealtyDeskError): pass
